import time
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from hermes.db import connection
from hermes.providers import Provider


class PlanConflict(Exception):
    """An open subscription already uses another plan."""


class RetryDelivery(Exception):
    """A concurrent reconciliation won. Retrieve the new state on redelivery."""


class OldAttempt(Exception):
    """Remote creation is still uncertain beyond Stripe's idempotency window."""


@dataclass(frozen=True)
class Notification:
    id: str
    kind: str
    subscription_id: str


def notification(event: dict) -> Notification | None:
    kind = event["type"]
    obj = event["data"]["object"]
    if kind in {
        "customer.subscription.created",
        "customer.subscription.updated",
        "customer.subscription.deleted",
        "customer.subscription.paused",
        "customer.subscription.resumed",
    }:
        sub = obj["id"]
    elif kind in {"invoice.paid", "invoice.payment_failed", "invoice.voided"}:
        details = (obj.get("parent") or {}).get("subscription_details") or {}
        sub = details.get("subscription") or obj.get("subscription")
        if not sub:  # Fatura avulsa.
            return None
    else:
        return None
    return Notification(event["id"], kind, sub)


def checkout(path: Path, provider: Provider, owner: str, plan: str) -> None:
    now = int(time.time())
    with connection(path, write=True) as db:
        # O simulador demonstra um ciclo. Após o vencimento, uma nova compra é possível.
        db.execute(
            "UPDATE orders SET status = 'canceled' WHERE owner = ? AND status = 'active' "
            "AND subscription_id GLOB 'sub_local_*' AND paid_until <= ?",
            (owner, now),
        )
        row = db.execute(
            "SELECT * FROM orders WHERE owner = ? AND status NOT IN ('canceled', 'incomplete_expired')",
            (owner,),
        ).fetchone()
        if row:
            if row["plan"] != plan:
                raise PlanConflict
            if row["subscription_id"]:
                return
            if now - row["created_at"] >= 23 * 3600:
                raise OldAttempt
            order_id = row["id"]
        else:
            order_id = uuid4().hex
            db.execute(
                "INSERT INTO orders(id, owner, plan, created_at) VALUES (?, ?, ?, ?)",
                (order_id, owner, plan, now),
            )

    # A reserva já é durável quando o provedor cria a assinatura e emite seus eventos.
    sub_id = provider.create(order_id, plan)
    with connection(path, write=True) as db:
        db.execute(
            "UPDATE orders SET subscription_id = ? WHERE id = ? AND subscription_id IS NULL",
            (sub_id, order_id),
        )


def reconcile(path: Path, provider: Provider, event: Notification) -> None:
    with connection(path) as db:
        if db.execute("SELECT 1 FROM processed_events WHERE event_id = ?", (event.id,)).fetchone():
            return
        known = db.execute(
            "SELECT revision FROM orders WHERE subscription_id = ?", (event.subscription_id,)
        ).fetchone()
    revision = known["revision"] if known else 0

    # I/O externo fora da transação. O teste de revisão impede gravar uma leitura obsoleta.
    state = provider.current(event.subscription_id)
    if state is None:
        return
    with connection(path, write=True) as db:
        row = db.execute("SELECT * FROM orders WHERE id = ?", (state.order_id,)).fetchone()
        if not row or row["subscription_id"] not in (None, event.subscription_id):
            return
        inserted = db.execute(
            "INSERT INTO processed_events(event_id, order_id, event_type, processed_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(event_id) DO NOTHING",
            (event.id, state.order_id, event.kind, int(time.time())),
        )
        if inserted.rowcount == 0:
            return
        if row["revision"] != revision:
            raise RetryDelivery
        end = state.paid_until
        if end is None and state.status in {"active", "past_due"}:
            end = row["paid_until"]  # Período já quitado, sem conceder um novo ciclo.
        db.execute(
            "UPDATE orders SET subscription_id = ?, status = ?, paid_until = ?, "
            "revision = revision + 1 WHERE id = ?",
            (event.subscription_id, state.status, end, state.order_id),
        )


def latest(path: Path, owner: str) -> dict | None:
    with connection(path) as db:
        row = db.execute(
            "SELECT plan, status, paid_until, subscription_id FROM orders WHERE owner = ? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (owner,),
        ).fetchone()
    if not row:
        return None
    end = row["paid_until"]
    return {
        "plan": row["plan"],
        "status": row["status"],
        "paid_until": end,
        "has_access": row["status"] in {"active", "past_due"} and (end or 0) > time.time(),
        "can_retry": row["status"] == "pending" and row["subscription_id"] is None,
    }
