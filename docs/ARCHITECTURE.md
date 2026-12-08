# Arquitetura — idempotent-webhooks

## Contexto

A `loja_01` recebe eventos de pagamento de um provedor fictício. O provedor
garante **at-least-once**: o mesmo evento pode chegar duas vezes, eventos podem
chegar fora de ordem e uma entrega pode ser reenviada horas depois. O serviço
precisa transformar essa entrega caótica em um estado financeiro determinístico.

## Camadas e regra de dependências

```
interfaces/        FastAPI, validacao de borda, auth, rate limit, headers
    │  depende de
application/       casos de uso + portas (Protocols)
    │  depende de
domain/            entidades, assinatura, ordenacao, transicoes (sem I/O)
    ▲
infrastructure/    implementa as portas: SQLite, gateway sandbox, HTTP, clock
```

- `domain` não importa FastAPI, SQLite, HTTP ou `os.environ`.
- `application` depende apenas de `domain` e de suas próprias portas.
- `infrastructure` pode importar `application` e `domain`, nunca `interfaces`.
- `interfaces` monta o grafo em `create_app()`; não cria conexão global.

## Sequência do webhook de entrada

```
Provedor        FastAPI              ProcessPaymentWebhook        SQLite          Gateway
   │               │                          │                    │                │
   │ POST corpo    │                          │                    │                │
   ├──────────────▶│                          │                    │                │
   │               │ 1. content-length ≤ 64K  │                    │                │
   │               │ 2. rate limit por IP     │                    │                │
   │               │ 3. HMAC(timestamp.corpo) │                    │                │
   │               │    + janela de 5 min     │                    │                │
   │               │ 4. Pydantic extra=forbid │                    │                │
   │               ├─────────────────────────▶│                    │                │
   │               │                          │ 5. is_processed?   │                │
   │               │                          ├───────────────────▶│                │
   │               │                          │◀── sim → DUPLICATE │                │
   │               │                          │ 6. get_transaction │                │
   │               │                          ├───────────────────▶│                │
   │               │                          │ 7. version antiga? │                │
   │               │                          │    → STALE         │                │
   │               │                          │ 8. transicao valida?                │
   │               │                          │    → INVALID       │                │
   │               │                          │ 9. claim_event     │                │
   │               │                          ├───────────────────▶│ INSERT OR IGNORE│
   │               │                          │ 10. se CAPTURED: charge(evt:<id>)   │
   │               │                          ├────────────────────────────────────▶│
   │               │                          │ 11. save_transaction                │
   │               │                          ├───────────────────▶│                │
   │               │◀── 200 {outcome} ────────┤                    │                │
   │◀──────────────┤                          │                    │                │
```

Em falha do gateway no passo 10, `release_event` remove a reserva e a exceção
sobe: o provedor reenvia e o processamento é retomado sem cobrança dupla.

## Máquina de estados do pagamento

Estados: `pending`, `authorized`, `captured`, `failed`, `refunded`.

```
                 payment.authorized            payment.captured
      (novo) ───────────────────────▶ authorized ─────────────────▶ captured
        │                                  │                          │
        │ payment.failed                   │ payment.failed           │ payment.refunded
        ▼                                  ▼                          ▼
      failed                             failed                    refunded

      (novo) ─── payment.captured ──────────────────────────────────▶ captured
      (novo) ─── payment.failed ────────────────────────────────────▶ failed
      (novo) ─── payment.refunded ──────────────────────────────────▶ refunded

      failed    → (terminal)
      refunded  → (terminal)
```

Transições proibidas (levantam `InvalidTransitionError`):

| De | Para | Exemplo de evento |
|---|---|---|
| `authorized` | `refunded` | estorno antes de capturar |
| `captured` | `authorized` | autorização atrasada após captura |
| `captured` | `failed` | falha atrasada após captura |
| `failed` | qualquer | transação morta |
| `refunded` | qualquer | estorno é terminal |

A criação (`None → estado`) aceita qualquer evento para tolerar a primeira
entrega chegando fora de ordem; nesse caso a `version` é a barreira que impede
um evento antigo de retroceder o estado. `PENDING` existe para transações
criadas localmente antes do primeiro evento e só aceita `authorized`/`failed`.

## Dedupe e concorrência

`processed_events(event_id TEXT PRIMARY KEY)` é a fonte de verdade do dedupe.
Duas réplicas que recebem o mesmo evento executam `INSERT OR IGNORE`; apenas uma
insere (`rowcount == 1`) e segue para o efeito. A transação é gravada com
`ON CONFLICT ... WHERE excluded.version >= transactions.version`, uma segunda
barreira contra regressão de estado.

## Envio de saída (retry)

`WebhookDispatcher` assina cada tentativa com timestamp próprio:

```
tentativa 1 ──2xx──▶ fim
     │ 5xx/429/408
     ▼
sleep base*2^0 * jitter(±50%)
tentativa 2 ──2xx──▶ fim
     │ ...
     ▼
tentativa N (max_attempts=6) ──▶ falha reportada para DLQ operacional
```

Erros 4xx (exceto 408/425/429) são permanentes e interrompem o retry. O jitter
é proporcional (`[1-j, 1+j]`) e injetável por `random_source` nos testes.

## Conciliação

`ReconcilePayments` compara apenas transações `captured` locais com linhas
`captured` do extrato no período. Classifica:

| Divergência | Significado | Ação sugerida |
|---|---|---|
| `missing_local` | provedor liquidou, não há estado local | investigar evento perdido e reprocessar |
| `missing_provider` | local capturou, provedor não liquidou | bloquear saque e abrir disputa |
| `amount_mismatch` | valores diferentes | comparar taxas/estornos parciais |
| `status_mismatch` | status divergente | reservado para evolução do adaptador |

## Limites conhecidos

- Rate limit e contadores são por processo (memória), não distribuídos.
- O gateway `SandboxPaymentGateway` é em memória; em produção, o adaptador real
  implementa `PaymentGateway` sem alterar o domínio.
- SQLite atende uma instância; o schema e o padrão de claim são portáveis para
  Postgres (`INSERT ... ON CONFLICT DO NOTHING`).
