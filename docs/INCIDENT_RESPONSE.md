# Resposta a incidentes — idempotent-webhooks

Plano específico para o recebimento de webhooks da `loja_01`. O incidente
narrado é o **vazamento do secret HMAC** seguido de **webhooks forjados/replay**.
O mesmo plano cobre replay isolado (sem vazamento) mudando a contenção inicial.

## 1. Classificação

| Severidade | Critério | Exemplos |
|---|---|---|
| **S1** | cobrança indevida em produção, secret exposto, dados financeiros corrompidos | secret em log público; capturas forjadas efetivadas |
| **S2** | tentativa massiva de forja/replay bloqueada, sem cobrança | 401 > 100/min por 10 min |
| **S3** | divergência de conciliação isolada, sem perda financeira | 1 transação `missing_provider` |
| **S4** | ruído operacional, evento rejeitado pontual | assinatura inválida esporádica |

Severidade inicial deste exemplo: **S1** (secret possivelmente exposto; forja
com assinatura válida é indistinguível de tráfego legítimo).

## 2. Detecção

Sinais e alertas:

- `rate(webhook_rejected_total{motivo="InvalidSignatureError"}[5m]) > 20`
  (aqui, derivado dos logs JSON);
- aumento de `outcome=processed` com `event_type=payment.captured` fora do
  horário comercial;
- `charged=true` sem pedido correspondente na `loja_01` (correlação com o
  serviço de pedidos);
- alerta do provedor informando rotação/incidente de chave;
- segredo encontrado em repositório, ticket ou log (`gitleaks`).

Consulta de detecção (LogQL, assumindo Loki):

```logql
sum by (level) (
  count_over_time({app="idempotent-webhooks"} |= "webhook rejeitado" [5m])
)
```

```logql
{app="idempotent-webhooks"} |= "evento processado"
  | json
  | status="captured"
  | line_format "{{.ts}} {{.event_id}} {{.transaction_id}}"
```

No SQLite local:

```sql
SELECT event_id, processed_at
FROM processed_events
WHERE processed_at >= datetime('now', '-30 minutes')
ORDER BY processed_at DESC;
```

## 3. Contenção (meta: 15 minutos)

1. **Declarar S1** no canal `#incidentes-loja01` e abrir a ponte.
2. **Ativar modo somente leitura** no webhook: variável
   `LOJA01_WEBHOOK_INGEST_ENABLED=false` (feature flag operacional) ou remover a
   rota do balanceador. O provedor acumula e reenvia; nada é perdido.
3. **Rotacionar o secret de entrada** imediatamente:
   ```bash
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   # atualizar no cofre e no painel do provedor; reiniciar a API
   ```
   Enquanto a rotação não propaga, bloquear na borda os IPs de origem do ataque
   (lista do WAF) — nunca confiar só nisso.
4. **Rotacionar a API key admin** e revisar acessos:
   ```bash
   # revogar a chave antiga no cofre; emitir nova; conferir logs de /admin/*
   ```
5. **Congelar cobranças**: acionar o gateway para `capture_paused` e suspender
   `WebhookDispatcher` de saída para não propagar estado suspeito.
6. **Snapshot do banco** antes de qualquer limpeza:
   ```bash
   sqlite3 data/webhooks.db ".backup '/forense/webhooks-$(date +%s).db'"
   sha256sum /forense/webhooks-*.db > /forense/hashes.txt
   ```

## 4. Erradicação e recuperação

1. Identificar a janela de exposição: primeiro e último `event_id` com
   assinatura válida e origem anômala. Comparar com o extrato do provedor.
2. **Não deletar** `processed_events`. Marcar eventos suspeitos em uma tabela
   de quarentena (`event_quarantine`) com motivo e operador.
3. Reverter capturas indevidas via API do provedor (estorno) usando a chave
   idempotente original; registrar protocolo.
4. Reprocessar com segurança os eventos legítimos retidos:
   ```bash
   # com o novo secret ativo, o provedor reenvia a partir do último event_id
   # confirmado; o dedupe por event_id torna o reenvio seguro
   ```
5. Rodar a conciliação e exigir `is_balanced=true` antes de retomar:
   ```bash
   curl -s -X POST http://localhost:8000/admin/reconcile \
     -H "X-API-Key: $LOJA01_ADMIN_API_KEY" | jq '.is_balanced, .divergences'
   ```
6. Só então religar a ingestão e o dispatcher. Acompanhar 401 e cobranças por
   24 h.

## 5. Evidências e forense

Preservar, com hash SHA-256 e cadeia de custódia:

- snapshot SQLite e arquivos `-wal`/`-shm`;
- export dos logs JSON do período (não editar; guardar o original);
- headers e corpos rejeitados, se retidos pelo proxy (não persistimos corpo por
  padrão);
- lista de IPs/ASNs e user-agents;
- IDs de cobrança e estornos no provedor;
- timeline assinada por quem coletou (nome, hora, caminho, hash).

Nunca copiar segredos para o ticket. Se o secret aparecer em evidência,
referenciar apenas o identificador da versão.

## 6. Notificação (LGPD art. 48)

Quem decide: **Encarregado (DPO) da loja_01**, com apoio de Segurança e
Jurídico. Prazo interno: rascunho em **24 h**, decisão em **48 h**; ANPD e
titulares "em prazo razoável" (Resolução CD/ANPD nº 15/2024 orienta 3 dias úteis
para casos de risco relevante).

Neste repositório **não há PII persistida** (sem nome, e-mail, CPF ou cartão).
A avaliação deve confirmar se dados de pagamento (valor, identificador opaco,
horário) são suficientes para identificar titulares. Se não houver risco
relevante, registrar a decisão de não notificar com justificativa. Se houver
cobrança indevida identificável, notificar os titulares afetados e a ANPD.

Conteúdo mínimo do registro: data/hora, natureza dos dados, titulares
envolvidos, medidas técnicas, risco, decisão e responsável.

## 7. Comunicação

**E-mail para titulares afetados (se aplicável):**

> Assunto: Comunicação de incidente de segurança — loja_01
>
> Prezado(a) cliente,
>
> Identificamos um acesso não autorizado ao mecanismo de confirmação de
> pagamentos da loja_01 entre [início] e [fim]. Nesse intervalo, uma chave de
> assinatura pode ter sido exposta e usada para enviar confirmações falsas.
> Não armazenamos número de cartão, CPF ou senha neste sistema. Identificamos
> [N] transações potencialmente afetadas e já iniciamos o estorno/ajuste.
>
> Por segurança, recomendamos conferir sua fatura e, se notar cobrança
> desconhecida, responder este e-mail ou ligar para [canal]. Nenhuma ação é
> necessária para continuar usando a loja.
>
> Encarregado de Dados — loja_01 — privacidade@loja01.example

**Nota pública:**

> A loja_01 detectou e conteve um incidente que afetou confirmações de
> pagamento entre [datas]. A chave envolvida foi revogada, cobranças indevidas
> estão sendo estornadas e reforçamos a rotação de credenciais e os alertas de
> assinatura inválida. Não houve exposição de dados de cartão. Atualizações em
> [status.loja01.example].

## 8. Pós-incidente

| Ação | Dono | Prazo |
|---|---|---|
| Suportar dois secrets ativos durante rotação | Backend | 15 dias |
| Alerta de 401 > 20/5min e captura fora de padrão | SRE | 7 dias |
| Correlação automática captura ↔ pedido antes de cobrar | Backend | 30 dias |
| Teste de mesa de replay/forja | Segurança | 30 dias |
| Revisar retenção e acesso aos logs | DPO | 30 dias |

RCA em 5 dias úteis, sem culpa individual, com linha do tempo e ações
verificáveis.

## 9. Exemplo narrado — vazamento do secret HMAC (S1)

**Contexto:** `loja_01`, terça-feira, véspera de campanha. O secret
`LOJA01_WEBHOOK_SECRET` foi colado por engano em um ticket de suporte interno
que virou export para um fornecedor.

**T+0 — detecção.** O alerta de 401 dispara: 340 rejeições em 5 minutos, todas
`InvalidSignatureError`, de três IPs. Ao mesmo tempo, o painel do provedor
mostra 62 eventos `payment.captured` aceitos (`200 processed`) com
`transaction_id` que não existem no serviço de pedidos.

```logql
{app="idempotent-webhooks"} |= "evento processado"
  | json | status="captured"
  | unwrap latency_ms
```

**T+8min — contenção.** Incidente S1 declarado. Ingestão desligada
(`LOJA01_WEBHOOK_INGEST_ENABLED=false`), secret rotacionado, API key admin
revogada, capturas pausadas no gateway. Snapshot do SQLite com hash.

**T+22min — avaliação.** 62 transações forjadas, 41 cobranças efetivadas
(R$ 38.420,00). Nenhum dado pessoal no banco: apenas ids opacos, valores e
timestamps. O provedor confirma que os 41 pagamentos usaram a chave vazada.

**T+1h — erradicação.** Estorno em massa das 41 cobranças com a chave
idempotente original; 62 eventos marcados em quarentena; dispatcher religado
somente após conciliação `is_balanced=true`. O provedor reenviou os eventos
legítimos retidos; o dedupe impediu duplicidade.

**T+3h — notificação.** DPO decide notificar os 41 titulares por e-mail e
registrar na ANPD por risco relevante (cobrança indevida identificável). Texto
da seção 7. Suporte recebe FAQ; status page publicada.

**T+1dia — recuperação.** Todos os estornos confirmados; zero divergências na
conciliação; monitoramento de 401 volta ao baseline.

**T+5dias — correção.** O código passa a aceitar **dois secrets** (atual e
anterior) com `key_id` no header, permitindo rotação sem janela de perda. Um
teste de regressão garante que assinatura com secret revogado retorna 401 e que
evento antigo não sobrescreve estado. Alerta de 401 e de captura sem pedido
entram no runbook. Lição: segredo nunca em ticket; usar cofre com auditoria e
rotação trimestral.
