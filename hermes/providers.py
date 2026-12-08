import calendar
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

import stripe

from hermes.catalog import PLANS
from hermes.db import connection


@dataclass(frozen=True)
class Snapshot:
    order_id: str
    status: str
    paid_until: int | None


class Provider(Protocol):
    def create(self, order_id: str, plan: str) -> str: ...
    def current(self, subscription_id: str) -> Snapshot | None: ...


class LocalProvider:
    def __init__(self, path: Path):
        self.path = path

    def create(self, order_id: str, plan: str) -> str:
        now = datetime.now(UTC)
        year, month = divmod(now.year * 12 + now.month - 1 + PLANS[plan].months, 12)
        day = min(now.day, calendar.monthrange(year, month + 1)[1])
        end = now.replace(year=year, month=month + 1, day=day)
        with connection(self.path, write=True) as db:
            db.execute(
                "INSERT INTO simulated_subscriptions(order_id, period_end) VALUES (?, ?) "
                "ON CONFLICT(order_id) DO NOTHING",
                (order_id, int(end.timestamp())),
            )
        return f"sub_local_{order_id}"

    def current(self, subscription_id: str) -> Snapshot | None:
        order_id = subscription_id.removeprefix("sub_local_")
        with connection(self.path) as db:
            row = db.execute(
                "SELECT period_end FROM simulated_subscriptions WHERE order_id = ?", (order_id,)
            ).fetchone()
        return Snapshot(order_id, "active", row["period_end"]) if row else None


class StripeProvider:
    def __init__(self, key: str, product_id: str):
        if not key.startswith("sk_test_") or not product_id.startswith("prod_"):
            raise ValueError("Configure a chave sk_test_ e o produto prod_ da sandbox.")
        self.product_id = product_id
        self.client = stripe.StripeClient(
            key,
            stripe_version="2025-08-27.basil",
            http_client=stripe.RequestsClient(timeout=5),
            max_network_retries=1,
        ).v1

    def create(self, order_id: str, plan: str) -> str:
        selected = PLANS[plan]
        metadata = {"application": "hermes", "order_id": order_id, "plan": plan}
        customer = self.client.customers.create(
            {"metadata": metadata}, options={"idempotency_key": f"{order_id}-customer"}
        )
        card = self.client.payment_methods.attach(
            "pm_card_visa",
            {"customer": customer.id},
            options={"idempotency_key": f"{order_id}-card"},
        )
        price = {
            "currency": "brl",
            "product": self.product_id,
            "unit_amount": selected.cents,
            "recurring": {"interval": "month", "interval_count": selected.months},
        }
        subscription = self.client.subscriptions.create(
            {
                "customer": customer.id,
                "items": [{"price_data": price}],
                "default_payment_method": card.id,
                "payment_behavior": "allow_incomplete",
                "metadata": metadata,
            },
            options={"idempotency_key": f"{order_id}-subscription"},
        )
        return subscription.id

    def current(self, subscription_id: str) -> Snapshot | None:
        sub = self.client.subscriptions.retrieve(subscription_id, {"expand": ["latest_invoice"]})
        meta = sub.metadata
        if (
            sub.livemode
            or meta.get("application") not in {"hermes", "orbita"}
            or not meta.get("order_id")
        ):
            return None
        invoice = sub.latest_invoice
        items = sub["items"]["data"]
        paid_until = None
        if sub.status == "active" and invoice and invoice.status == "paid" and len(items) == 1:
            item = items[0]
            price = item.price
            plan = PLANS.get(meta.get("plan"))
            if (
                plan
                and price.product == self.product_id
                and price.currency == "brl"
                and price.unit_amount == plan.cents
                and price.recurring.interval == "month"
                and price.recurring.interval_count == plan.months
                and invoice.amount_paid >= plan.cents
            ):
                for line in invoice.lines.data:
                    details = (line.parent or {}).get("subscription_item_details") or {}
                    if details.get("subscription_item") == item.id and not details.get("proration"):
                        paid_until = min(line.period.end, item.current_period_end)
                        break
        return Snapshot(meta["order_id"], sub.status, paid_until)
