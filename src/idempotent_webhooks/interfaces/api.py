"""Borda HTTP: FastAPI com validacao, auth, rate limit e headers seguros."""

from __future__ import annotations

import hmac
import json
import logging
import re
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import FastAPI, Header, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ..application.dto import ProcessOutcome, ProcessResult
from ..application.ports import Clock, EventStore, PaymentGateway
from ..application.process_webhook import ProcessPaymentWebhook
from ..application.reconcile import ReconcilePayments
from ..config import Settings
from ..domain.errors import DomainError
from ..domain.models import (
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    EventType,
    PaymentEvent,
    ReconciliationReport,
)
from ..domain.signatures import verify_webhook

logger = logging.getLogger("idempotent_webhooks.access")

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{8,64}$")


class WebhookPayload(BaseModel):
    """Payload de entrada; `extra=forbid` rejeita campos desconhecidos."""

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_.:-]+$")
    event_type: EventType
    transaction_id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_.:-]+$")
    amount_cents: int = Field(ge=0, le=100_000_000)
    occurred_at: datetime
    version: int = Field(ge=1, le=1_000_000_000)

    @field_validator("occurred_at")
    @classmethod
    def _require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("occurred_at precisa de timezone")
        return value


class ProcessResponse(BaseModel):
    outcome: ProcessOutcome
    event_id: str
    transaction_id: str
    status: str | None
    charged: bool

    @classmethod
    def from_result(cls, result: ProcessResult) -> ProcessResponse:
        return cls(
            outcome=result.outcome,
            event_id=result.event_id,
            transaction_id=result.transaction_id,
            status=result.status,
            charged=result.charged,
        )


class DivergenceResponse(BaseModel):
    kind: str
    transaction_id: str
    local_amount_cents: int | None
    provider_amount_cents: int | None
    detail: str


class ReconciliationResponse(BaseModel):
    period_start: datetime
    period_end: datetime
    local_count: int
    provider_count: int
    is_balanced: bool
    divergences: list[DivergenceResponse]

    @classmethod
    def from_report(cls, report: ReconciliationReport) -> ReconciliationResponse:
        return cls(
            period_start=report.period_start,
            period_end=report.period_end,
            local_count=report.local_count,
            provider_count=report.provider_count,
            is_balanced=report.is_balanced,
            divergences=[
                DivergenceResponse(
                    kind=item.kind.value,
                    transaction_id=item.transaction_id,
                    local_amount_cents=item.local_amount_cents,
                    provider_amount_cents=item.provider_amount_cents,
                    detail=item.detail,
                )
                for item in report.divergences
            ],
        )


class TransactionResponse(BaseModel):
    transaction_id: str
    status: str
    amount_cents: int
    version: int
    occurred_at: datetime
    updated_at: datetime


class SlidingWindowRateLimiter:
    """Rate limit em memoria, por chave, janela deslizante de 60 s."""

    def __init__(self, limit_per_minute: int) -> None:
        self._limit = limit_per_minute
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, now_epoch: float) -> bool:
        cutoff = now_epoch - 60.0
        with self._lock:
            bucket = self._hits.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self._limit:
                return False
            bucket.append(now_epoch)
            return True


def _client_key(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",", 1)[0].strip()
    return request.client.host if request.client else "unknown"


def _parse_iso(value: str, field: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail=f"{field} invalido"
        ) from exc
    if parsed.tzinfo is None:
        raise HTTPException(status_code=422, detail=f"{field} sem timezone")
    return parsed


def _validate_payload(raw: object) -> WebhookPayload:
    """Converte erro de schema em 422 sem ecoar o payload recebido."""
    try:
        return WebhookPayload.model_validate(raw)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="payload invalido") from exc


def create_app(
    *,
    settings: Settings,
    store: EventStore,
    gateway: PaymentGateway,
    clock: Clock,
) -> FastAPI:
    """Composition root da borda; dependencias sao injetadas."""
    app = FastAPI(
        title="loja_01 idempotent webhooks",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    limiter = SlidingWindowRateLimiter(settings.rate_limit_per_minute)
    process_webhook = ProcessPaymentWebhook(store=store, gateway=gateway, clock=clock)
    reconcile = ReconcilePayments(store=store, gateway=gateway)

    @app.middleware("http")
    async def hardening_middleware(request: Request, call_next: Any) -> Response:
        started = time.perf_counter()
        request_id = request.headers.get("x-request-id", "")
        if not _REQUEST_ID_RE.fullmatch(request_id):
            request_id = uuid.uuid4().hex

        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                declared = int(content_length)
            except ValueError:
                return JSONResponse(status_code=400, content={"detail": "requisicao invalida"})
            if declared > settings.max_payload_bytes:
                return JSONResponse(
                    status_code=413,
                    content={"detail": "payload acima do limite"},
                )

        if not limiter.allow(_client_key(request), clock.now().timestamp()):
            response = JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content={"detail": "muitas requisicoes"},
            )
        else:
            response = await call_next(request)

        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        response.headers["Cache-Control"] = "no-store"
        logger.info(
            "http_request request_id=%s method=%s path=%s status=%s latency_ms=%.2f",
            request_id,
            request.method,
            request.url.path,
            response.status_code,
            (time.perf_counter() - started) * 1000,
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            },
        )
        return response

    @app.get("/health/live")
    def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    def ready() -> dict[str, str]:
        try:
            store.processed_event_count()
        except Exception as exc:
            logger.exception("readiness falhou")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="dependencia indisponivel"
            ) from exc
        return {"status": "ok"}

    @app.post("/webhooks/payments", response_model=ProcessResponse)
    async def receive_payment_webhook(
        request: Request,
        timestamp: Annotated[str | None, Header(alias=TIMESTAMP_HEADER)] = None,
        signature: Annotated[str | None, Header(alias=SIGNATURE_HEADER)] = None,
    ) -> ProcessResponse:
        body = await request.body()
        if len(body) > settings.max_payload_bytes:
            raise HTTPException(
                status_code=413,
                detail="payload acima do limite",
            )
        if timestamp is None or signature is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="assinatura ausente"
            )
        try:
            verify_webhook(
                secret=settings.webhook_secret.get_secret_value(),
                timestamp=timestamp,
                signature=signature,
                body=body,
                now_epoch=clock.epoch(),
                window_seconds=settings.replay_window_seconds,
            )
        except DomainError as exc:
            logger.warning("webhook rejeitado motivo=%s", type(exc).__name__)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="assinatura invalida"
            ) from exc

        try:
            raw = json.loads(body)
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="payload invalido"
            ) from exc
        payload = _validate_payload(raw)
        event = PaymentEvent(
            event_id=payload.event_id,
            event_type=payload.event_type,
            transaction_id=payload.transaction_id,
            amount_cents=payload.amount_cents,
            occurred_at=payload.occurred_at,
            version=payload.version,
        )
        result = process_webhook.execute(event)
        return ProcessResponse.from_result(result)

    def _require_admin(api_key: str | None) -> None:
        if api_key is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="credencial ausente"
            )
        expected = settings.admin_api_key.get_secret_value()
        if not hmac.compare_digest(expected, api_key):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="credencial invalida"
            )

    @app.post("/admin/reconcile", response_model=ReconciliationResponse)
    def run_reconciliation(
        period_start: str | None = None,
        period_end: str | None = None,
        x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    ) -> ReconciliationResponse:
        _require_admin(x_api_key)
        end = _parse_iso(period_end, "period_end") if period_end else clock.now()
        start = (
            _parse_iso(period_start, "period_start")
            if period_start
            else end - timedelta(hours=24)
        )
        if start > end:
            raise HTTPException(
                status_code=422,
                detail="period_start maior que period_end",
            )
        report = reconcile.execute(period_start=start, period_end=end)
        return ReconciliationResponse.from_report(report)

    @app.get("/admin/transactions/{transaction_id}", response_model=TransactionResponse)
    def get_transaction(
        transaction_id: str,
        x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    ) -> TransactionResponse:
        _require_admin(x_api_key)
        transaction = store.get_transaction(transaction_id)
        if transaction is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="transacao nao encontrada"
            )
        return TransactionResponse(
            transaction_id=transaction.transaction_id,
            status=transaction.status.value,
            amount_cents=transaction.amount_cents,
            version=transaction.version,
            occurred_at=transaction.occurred_at,
            updated_at=transaction.updated_at,
        )

    return app
