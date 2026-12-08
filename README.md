# idempotent-webhooks — webhooks de pagamento da loja_01

[![CI](https://github.com/MarianaDuartePenha/idempotent-webhooks/actions/workflows/ci.yml/badge.svg)](https://github.com/MarianaDuartePenha/idempotent-webhooks/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)

Recebimento **idempotente** de webhooks de pagamento da `loja_01`: assinatura
HMAC-SHA256 sobre o corpo cru, janela anti-replay, dedupe por `event_id`,
tolerância a entrega fora de ordem, reenvio com backoff exponencial e rotina de
conciliação contra o extrato do provedor fictício.

## O problema

Provedores de pagamento entregam o mesmo evento mais de uma vez, fora de ordem,
atrasados e, às vezes, com uma assinatura forjada. Um `POST` duplicado de
`payment.captured` não pode virar duas cobranças; um evento antigo não pode
regredir o status de `captured` para `authorized`; e um replay de uma entrega
legítima precisa ser aceito sem efeito colateral. Sem essas garantias, o
fechamento financeiro da `loja_01` diverged do extrato e o suporte passa a
investigar cobrança dupla.

## A solução

A borda valida a assinatura HMAC-SHA256 do **corpo cru** (com o timestamp dentro
do material assinado e `hmac.compare_digest`), rejeita timestamps fora de 5
minutos e só então desserializa o payload com Pydantic (`extra="forbid"`). O
caso de uso reserva o `event_id` em uma tabela com chave primária — a corrida
entre réplicas é resolvida pelo banco — e compara `version`/`occurred_at` com o
estado materializado antes de aplicar a transição. A cobrança no gateway usa a
chave `evt:<event_id>`, então nem retry interno nem replay geram segunda
cobrança. Webhooks de saída são assinados e reenviados com backoff exponencial e
jitter; a conciliação compara capturas locais com o extrato e classifica
divergências (ausente local, ausente no provedor, valor errado).

## Arquitetura

```
                    ┌──────────────────────── interfaces/ ────────────────────────┐
 provedor  ──POST──▶ │ FastAPI: HMAC + timestamp + rate limit + payload limit      │
 (loja_01)           │ headers de seguranca + request_id + log JSON                │
                    └───────────────────────────┬─────────────────────────────────┘
                                                │ PaymentEvent (validado)
                    ┌───────────────────────────▼─────────────────────────────────┐
                    │ application/ ProcessPaymentWebhook                          │
                    │  dedupe(event_id) → ordena(version) → transicao → cobranca  │
                    │  ReconcilePayments · WebhookDispatcher (retry + jitter)     │
                    └───────┬───────────────────────────────┬─────────────────────┘
                            │ portas                        │ portas
              ┌─────────────▼─────────────┐   ┌─────────────▼──────────────────┐
              │ EventStore                │   │ PaymentGateway / Transport     │
              │ SQLiteEventStore          │   │ SandboxPaymentGateway / HTTP   │
              └───────────────────────────┘   └────────────────────────────────┘
                            │
                    ┌───────▼──────── domain/ (puro, sem I/O) ───────┐
                    │ PaymentEvent · PaymentTransaction · estados    │
                    │ assinatura HMAC · ordenacao · divergencias     │
                    └────────────────────────────────────────────────┘
```

Regra de dependências: `interfaces → application → domain`;
`infrastructure` implementa as portas de `application`; `domain` não importa
nada de fora. O `Clock` é injetado, então janelas e backoff são testáveis sem
espera real.

## Como rodar

### Sem Docker

```bash
uv venv
uv pip install -e ".[dev]"
cp .env.example .env
uv run uvicorn idempotent_webhooks.main:app --reload --port 8000
```

### Com Docker

```bash
docker compose up --build
curl http://localhost:8000/health/live
```

### Testes e qualidade

```bash
uv run pytest
uv run ruff check .
uv run mypy src
uv run bandit -r src
uv run pip-audit
```

## Endpoints

| Método | Rota | Auth | Descrição |
|---|---|---|---|
| POST | `/webhooks/payments` | HMAC + timestamp | Recebe evento de pagamento; 200 para processado, duplicado ou antigo |
| GET | `/health/live` | pública | Liveness |
| GET | `/health/ready` | pública | Readiness (consulta o store) |
| POST | `/admin/reconcile` | `X-API-Key` | Compara capturas locais com o extrato (`period_start`, `period_end`) |
| GET | `/admin/transactions/{id}` | `X-API-Key` | Consulta o estado materializado de uma transação |

Headers do webhook de entrada: `X-Loja01-Timestamp` (epoch em segundos) e
`X-Loja01-Signature` (`hex(HMAC-SHA256(secret, timestamp + "." + corpo_cru))`).
Os mesmos headers são usados na saída, para o cliente validar.

## Testes

```
$ uv run pytest
112 passed
TOTAL  663 stmts  118 branches  96.54% coverage
Required test coverage of 88% reached.
```

A suíte cobre assinatura inválida (401), timestamp velho/futuro (401), replay
idempotente (200 sem dupla cobrança), evento duplicado, evento fora de ordem,
transição proibida, falha do gateway com liberação da reserva, retry até
sucesso com clock fake, conciliação com transação faltando e valor errado,
mascaramento de PII e os adaptadores SQLite/HTTP. A meta de cobertura é ≥ 88%,
com `--cov-fail-under=88` no `pyproject.toml`.

## Decisões técnicas

- **HMAC sobre o corpo cru, não sobre o JSON reserializado.** Qualquer mudança
  de espaçamento ou ordem de chaves invalidaria a assinatura; ler `request.body()`
  antes do Pydantic preserva os bytes exatos.
- **Dedupe no banco, não em memória.** `processed_events.event_id` é PRIMARY KEY:
  duas réplicas concorrentes não conseguem processar o mesmo evento duas vezes.
- **`version` como ordenação primária.** `occurred_at` do provedor pode ter
  clock skew; a versão monotônica por transação é a fonte de verdade e o
  timestamp é apenas desempate.
- **Reserva antes do efeito, liberação em falha.** O evento é marcado antes da
  cobrança e a marca é removida se o gateway falhar, permitindo retry seguro.
- **Retry só em 408/425/429/5xx.** Erro 4xx é permanente e não deve martelar o
  cliente; jitter proporcional evita thundering herd.
- **Gateway sandbox explícito.** O adaptador em memória implementa a porta e
  documenta que a integração real com adquirente é substituível sem tocar no
  domínio.

## Segurança

Segredos apenas em variáveis de ambiente (`.env.example` com valores falsos),
comparação de assinatura em tempo constante, janela anti-replay, limite de
payload (64 KiB), rate limit por IP, headers HSTS/CSP/nosniff/frame-deny,
autorização por API key nas rotas administrativas e logs JSON com mascaramento
de e-mail/CPF/cartão. Detalhes e modelo STRIDE em [SECURITY.md](SECURITY.md);
resposta a incidente de webhook forjado/replay e vazamento de secret em
[docs/INCIDENT_RESPONSE.md](docs/INCIDENT_RESPONSE.md).

## English summary

Idempotent payment-webhook intake for the fictional `loja_01` store: raw-body
HMAC-SHA256 verification with a 5-minute replay window, event-id deduplication
backed by a SQLite primary key, version-based out-of-order tolerance, idempotent
gateway charging, outbound delivery with exponential backoff plus jitter, and a
reconciliation job that flags missing/mismatched captures. Clean architecture
with injected `Clock`, `EventStore`, `PaymentGateway` and transport ports.
FastAPI edge with payload limits, rate limiting, security headers and admin API
keys. Tests use a fake clock and an in-memory provider; no external service is
required. Portuguese docs, MIT license, Docker image runs as non-root.
