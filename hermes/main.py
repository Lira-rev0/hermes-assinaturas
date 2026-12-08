import asyncio
import hashlib
import logging
import os
import re
import secrets
import sqlite3
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict
from pathlib import Path
from typing import Literal

import stripe
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from hermes import billing
from hermes.catalog import LESSONS, PLANS
from hermes.db import connection, initialize
from hermes.providers import LocalProvider, Provider, StripeProvider

STATIC = Path(__file__).parent / "static"
log = logging.getLogger(__name__)


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan: Literal["mensal", "semestral", "anual"]


def owner(request: Request, response: Response | None = None) -> str:
    token = request.cookies.get("hermes_demo") or request.cookies.get("orbita_demo", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        if response is None:
            raise HTTPException(401, "Abra a página de planos para iniciar a sessão de teste.")
        token = secrets.token_urlsafe(32)
        response.set_cookie(
            "hermes_demo",
            token,
            max_age=365 * 86400,
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
        )
    return hashlib.sha256(token.encode()).hexdigest()


def deliver_local(path: Path, provider: Provider) -> None:
    with connection(path) as db:
        rows = db.execute(
            "SELECT order_id FROM simulated_subscriptions WHERE delivered = 0 LIMIT 50"
        ).fetchall()
    for row in rows:
        order = row["order_id"]
        event = billing.Notification(f"evt_local_{order}", "invoice.paid", f"sub_local_{order}")
        billing.reconcile(path, provider, event)
        with connection(path, write=True) as db:
            db.execute(
                "UPDATE simulated_subscriptions SET delivered = 1 WHERE order_id = ?", (order,)
            )


async def dispatch_local(path: Path, provider: Provider) -> None:
    while True:
        try:
            await asyncio.to_thread(deliver_local, path, provider)
        except (sqlite3.OperationalError, billing.RetryDelivery):
            log.warning("Entrega simulada adiada. Uma nova tentativa ocorrerá em um segundo.")
        await asyncio.sleep(1)


def build_app(path: Path, provider: Provider, webhook_secret: str | None = None) -> FastAPI:
    local = isinstance(provider, LocalProvider)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        initialize(path)
        task = asyncio.create_task(dispatch_local(path, provider)) if local else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title="Hermes • Assinaturas", lifespan=lifespan)

    @app.middleware("http")
    async def private_responses(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(stripe.StripeError)
    @app.exception_handler(sqlite3.OperationalError)
    @app.exception_handler(billing.RetryDelivery)
    async def retry_later(_: Request, exc: Exception):
        log.warning("Operação adiada (%s).", type(exc).__name__)
        return JSONResponse(
            {"detail": "Serviço temporariamente indisponível. Tente novamente."},
            status_code=503,
            headers={"Retry-After": "2"},
        )

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/session")
    def session(request: Request, response: Response):
        return {
            "mode": "local" if local else "stripe",
            "plans": {key: asdict(value) for key, value in PLANS.items()},
            "subscription": billing.latest(path, owner(request, response)),
        }

    @app.post("/api/checkout", status_code=202)
    def subscribe(selection: Selection, request: Request):
        try:
            billing.checkout(path, provider, owner(request), selection.plan)
        except billing.PlanConflict as exc:
            raise HTTPException(409, "Esta sessão já tem outro plano em andamento.") from exc
        except billing.OldAttempt as exc:
            raise HTTPException(
                409, "Tentativa antiga. Confira o pedido na sandbox do Stripe."
            ) from exc
        return {"received": True}

    @app.get("/api/library")
    def library(request: Request):
        sub = billing.latest(path, owner(request))
        if not sub or not sub["has_access"]:
            raise HTTPException(403, "É necessário um período de assinatura pago e vigente.")
        return {"lessons": LESSONS}

    @app.post("/webhooks/stripe")
    async def webhook(request: Request):
        if not webhook_secret or local:
            raise HTTPException(404)
        raw = await request.body()
        try:
            event = stripe.Webhook.construct_event(
                raw, request.headers.get("Stripe-Signature", ""), webhook_secret
            )
            if event["livemode"] is not False:
                raise HTTPException(400, "Este endpoint aceita somente eventos de teste.")
            change = billing.notification(event)
        except (ValueError, KeyError, TypeError, stripe.SignatureVerificationError) as exc:
            raise HTTPException(400, "Evento ou assinatura inválida.") from exc
        if change:
            await run_in_threadpool(billing.reconcile, path, provider, change)
        return {"received": True}

    app.mount("/assets", StaticFiles(directory=STATIC), name="assets")
    return app


def create_app() -> FastAPI:
    mode = os.getenv("BILLING_MODE", "local")
    if mode not in {"local", "stripe"}:
        raise ValueError("BILLING_MODE deve ser local ou stripe.")
    path = (
        Path(os.getenv("HERMES_DATA_DIR") or os.getenv("ORBITA_DATA_DIR", "data"))
        / f"{mode}.sqlite3"
    )
    if mode == "local":
        return build_app(path, LocalProvider(path))
    secret = os.getenv("STRIPE_WEBHOOK_SECRET", "")
    if not secret.startswith("whsec_"):
        raise ValueError("Configure o segredo whsec_ do webhook de teste.")
    provider = StripeProvider(
        os.getenv("STRIPE_SECRET_KEY", ""), os.getenv("STRIPE_PRODUCT_ID", "")
    )
    return build_app(path, provider, secret)
