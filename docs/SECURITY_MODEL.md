# Modelo de segurança (detalhamento) — idempotent-webhooks

O resumo executivo e o checklist ficam em [`../SECURITY.md`](../SECURITY.md).
Este documento aprofunda decisões e superfícies de ataque.

## Por que assinar o corpo cru

Assinar o JSON reserializado (`json.dumps(payload)`) quebra a verificação quando
o provedor muda espaçamento, ordem de chaves ou escaping unicode. A borda lê
`await request.body()` **antes** de qualquer parse e calcula:

```
assinatura = hex(HMAC-SHA256(secret, timestamp + "." + corpo_cru))
```

O timestamp faz parte do material assinado. Sem isso, um atacante que captura
uma assinatura válida poderia reutilizá-la com um timestamp novo e furar a
janela anti-replay.

## Por que `compare_digest`

Comparação `==` de strings vaza tempo proporcional ao prefixo correto,
permitindo ataques de temporização. `hmac.compare_digest` é constante para o
tamanho e evita o oráculo.

## Por que reservar antes de cobrar

Se o efeito (cobrança) acontecesse antes do registro do `event_id`, uma queda
entre os dois passos permitiria cobrança dupla no retry. A ordem é:

1. `claim_event` (INSERT atômico);
2. `charge` idempotente com chave `evt:<event_id>`;
3. `save_transaction`.

Falha em (2) → `release_event` → retry seguro. Falha em (3) → o evento fica
reservado e a transação pode ser reconciliada; a cobrança já é idempotente.

## Superfície de ataque

| Superfície | Entrada não confiável | Mitigação |
|---|---|---|
| `POST /webhooks/payments` | corpo, headers, IP | HMAC, janela, schema, limite, rate limit |
| `POST /admin/reconcile` | API key, intervalo | comparação constante, validação de datas |
| `GET /admin/transactions/{id}` | id | regex implícita + SQL parametrizado |
| Webhook de saída | resposta do cliente | timeout, sem redirect, retry limitado |
| Logs | mensagens | máscara de PII, sem payload |

## Rotação de secret

O desenho suporta **duas chaves ativas** por endpoint (atual e anterior), mas
esta entrega implementa uma. A rotação operacional recomendada:

1. gerar novo secret (`secrets.token_urlsafe(48)`);
2. publicar no cofre e configurar o provedor para assinar com o novo;
3. aceitar o anterior por 24 h (requer evolução do schema de settings);
4. remover o anterior e auditar eventos rejeitados.

Enquanto a evolução não existe, a rotação é janela de manutenção: atualizar o
secret no provedor e no serviço em menos de 5 minutos, aceitando perda de
entregas durante a troca (o provedor reenvia).

## Segredos e CI

- Nenhum secret no repositório; `gitleaks` roda no CI.
- `pip-audit` audita o ambiente instalado; falha o build em CVE conhecida.
- `bandit` cobre `B105` (hardcoded password), `B301` (pickle), `B608` (SQL
  injection) e afins.
- A imagem Docker roda com usuário 10001 e `cap_drop: ALL`; o filesystem é
  read-only exceto o volume de dados.
