# Modelo de segurança — idempotent-webhooks

## Ativos

| Ativo | Classificação | Onde vive |
|---|---|---|
| Secret HMAC de entrada | interno/sensível | variável `LOJA01_WEBHOOK_SECRET` |
| API key administrativa | interno/sensível | variável `LOJA01_ADMIN_API_KEY` |
| Corpo do webhook (valor, id de transação) | interno | trânsito; persistido só como estado |
| Estado de transações | interno/financeiro | SQLite `transactions` |
| Eventos processados | interno | SQLite `processed_events` |
| Logs | interno | stdout JSON, mascarado |

O payload não contém nome, e-mail, CPF ou cartão. Ainda assim, qualquer campo
livre é tratado como não confiável e não é logado.

## Fronteiras de confiança

1. Internet → provedor (fora do controle da `loja_01`).
2. Provedor → API (autenticada por HMAC; não há mTLS neste escopo).
3. API → SQLite (mesmo host/container).
4. API → cliente de webhook (saída assinada, destino cadastrado).

## STRIDE

| Ameaça | Cenário | Controle | Código |
|---|---|---|---|
| **S**poofing | POST forjado em nome do provedor | HMAC-SHA256 do corpo cru + `compare_digest` | `domain/signatures.py` |
| **S**poofing | replay de entrega capturada | timestamp assinado + janela de 300 s + `event_id` único | `signatures.py`, `sqlite_store.py` |
| **T**ampering | alteração de valor no corpo | assinatura cobre os bytes exatos | `interfaces/api.py` (`request.body()`) |
| **T**ampering | evento antigo sobrescreve estado | `version`/`occurred_at` + guarda no UPSERT | `domain/ordering.py`, `sqlite_store.py` |
| **R**epudiation | cliente nega ter recebido webhook | assinatura de saída + `Idempotency-Key` + log com timestamp | `application/outbound.py` |
| **I**nformation disclosure | PII em log | formatter mascara e-mail/CPF/cartão | `observability.py` |
| **I**nformation disclosure | segredo em resposta de erro | detalhe genérico; técnico só no log | `interfaces/api.py` |
| **D**enial of service | payload gigante | limite 64 KiB (header + corpo lido) | `interfaces/api.py` |
| **D**enial of service | flood de webhooks | rate limit por IP (240/min padrão) | `SlidingWindowRateLimiter` |
| **E**levation of privilege | acesso à conciliação/extrato | API key admin comparada em tempo constante | `_require_admin` |
| **E**levation of privilege | path traversal em id | regex de id + consulta parametrizada | `WebhookPayload`, `sqlite_store.py` |

## Controles implementados

- [x] Validação Pydantic com `extra="forbid"`, limites e regex — `interfaces/api.py`.
- [x] HMAC sobre corpo cru, constant-time — `domain/signatures.py`.
- [x] Janela anti-replay de 5 min configurável — `Settings.replay_window_seconds`.
- [x] Dedupe atômico por `event_id` — `infrastructure/sqlite_store.py`.
- [x] SQL sempre parametrizado, sem f-string — `sqlite_store.py`.
- [x] Autorização explícita nas rotas admin — `interfaces/api.py`.
- [x] Rate limit e limite de payload — `interfaces/api.py`.
- [x] Headers HSTS, CSP, nosniff, frame-deny, no-store — `hardening_middleware`.
- [x] Erro genérico ao cliente; detalhe apenas no log — `api.py`.
- [x] Segredos via env; `.env` ignorado; `.env.example` com valores falsos.
- [x] Log JSON com `request_id` e mascaramento de PII — `observability.py`.
- [x] Dependências fixadas por `uv.lock`; CI roda `bandit`, `pip-audit`, `gitleaks`.
- [x] Docker multi-stage, non-root (UID 10001), `cap_drop: ALL`.
- [x] Saída não segue redirect e tem timeout — `infrastructure/http_transport.py`.

## Dados pessoais e LGPD

Este serviço foi desenhado para **não** persistir dados pessoais. O payload
canônico tem apenas identificadores opacos e valores. Ainda assim:

- e-mail/CPF/cartão são mascarados em qualquer log (`observability.mask_pii`);
- retenção de `processed_events`: 90 dias (sugerida) para dedupe e auditoria;
- retenção de `transactions`: conforme obrigação fiscal/financeira da `loja_01`;
- não há dado pessoal em URL; ids de transação são opacos;
- não há cookies, sessão ou tracking.

## Fora de escopo

- mTLS com o provedor e rotação automática de chaves (proposta em
  `docs/INCIDENT_RESPONSE.md`);
- WAF/Proteção DDoS de borda (responsabilidade da infraestrutura);
- criptografia em repouso do volume SQLite (responsabilidade do host);
- rate limit distribuído entre réplicas.

## Verificação local

```bash
uv run ruff check .
uv run mypy src
uv run pytest
uv run bandit -r src -q
uv run pip-audit
uv run detect-secrets scan --all-files   # opcional; CI usa gitleaks
grep -ri "TERMO_PROIBIDO" . && echo "FALHA: termo proibido" || echo "ok"
```
