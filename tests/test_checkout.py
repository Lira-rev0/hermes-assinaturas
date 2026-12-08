import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
import stripe
from conftest import counts, purchase, send_event
from fastapi.testclient import TestClient

from hermes import billing
from hermes.db import connection, initialize
from hermes.main import build_app, create_app, deliver_local
from hermes.providers import LocalProvider


@pytest.mark.parametrize(("plan", "months"), [("mensal", 1), ("semestral", 6), ("anual", 12)])
def test_three_plans(client, plan, months, db_path):
    assert client.get("/api/session").json()["plans"][plan]["months"] == months
    purchase(client, plan)
    assert client.get("/api/session").json()["subscription"]["plan"] == plan
    purchase(client, plan)
    assert counts(db_path) == (1, 0)
    assert client.get("/api/library").status_code == 403


def test_plan_price_and_personal_data_cannot_be_overridden(client):
    for body in (
        {"plan": "vip"},
        {"plan": "mensal", "price": 1},
        {"plan": "mensal", "card": "fictional"},
        {"plan": "mensal", "email": "fictional"},
    ):
        assert client.post("/api/checkout", json=body).status_code == 422
    purchase(client)
    assert client.post("/api/checkout", json={"plan": "anual"}).status_code == 409


def test_session_is_private_and_content_requires_payment(client, app):
    purchase(client)
    assert send_event(client).status_code == 200
    assert client.get("/api/library").headers["Cache-Control"] == "no-store"
    with TestClient(app) as other:
        assert other.get("/api/session").json()["subscription"] is None
        assert other.get("/api/library").status_code == 403


def test_ambiguous_creation_reuses_same_order_and_event_can_finish(client, sandbox, monkeypatch):
    seen = []

    def timeout(order_id, plan):
        seen.append(order_id)
        sandbox.order = order_id
        raise stripe.APIConnectionError("simulated timeout")

    monkeypatch.setattr(sandbox, "create", timeout)
    for _ in range(2):
        assert client.post("/api/checkout", json={"plan": "mensal"}).status_code == 503
    assert seen[0] == seen[1]
    assert send_event(client).status_code == 200
    assert client.get("/api/library").status_code == 200


def test_concurrent_checkout_reserves_single_order(db_path, sandbox, monkeypatch):
    initialize(db_path)
    barrier = Barrier(2)
    seen = []

    def create(order, plan):
        seen.append(order)
        barrier.wait(timeout=5)
        return "sub_demo"

    monkeypatch.setattr(sandbox, "create", create)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: billing.checkout(db_path, sandbox, "owner", "anual"), range(2)))
    assert len(set(seen)) == 1
    assert counts(db_path) == (1, 0)


def test_local_delivery_survives_restart_and_can_repeat(db_path):
    initialize(db_path)
    provider = LocalProvider(db_path)
    billing.checkout(db_path, provider, "owner", "semestral")
    assert not billing.latest(db_path, "owner")["has_access"]
    with TestClient(build_app(db_path, LocalProvider(db_path))) as client:
        assert client.get("/").status_code == 200
        deadline = time.monotonic() + 5
        while not billing.latest(db_path, "owner")["has_access"]:
            assert time.monotonic() < deadline
            time.sleep(0.02)
        assert client.post("/webhooks/stripe").status_code == 404
    deliver_local(db_path, provider)
    assert counts(db_path) == (1, 1)


def test_local_expiry_allows_another_plan(db_path):
    initialize(db_path)
    provider = LocalProvider(db_path)
    billing.checkout(db_path, provider, "owner", "mensal")
    deliver_local(db_path, provider)
    with connection(db_path, write=True) as db:
        db.execute("UPDATE orders SET paid_until = 1")
    billing.checkout(db_path, provider, "owner", "anual")
    assert billing.latest(db_path, "owner")["plan"] == "anual"


def test_stripe_mode_fails_closed_with_live_key(monkeypatch):
    monkeypatch.setenv("BILLING_MODE", "stripe")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_fictional")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_live_invalid_for_testing")
    monkeypatch.setenv("STRIPE_PRODUCT_ID", "prod_test")
    with pytest.raises(ValueError, match="sk_test_"):
        create_app()
