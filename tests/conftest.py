import hashlib
import hmac
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hermes.db import connection
from hermes.main import build_app
from hermes.providers import Snapshot

SECRET = "whsec_pytest_fictional"


class Sandbox:
    def __init__(self):
        self.order = None
        self.status = "active"
        self.end = int(time.time()) + 86400
        self.reads = 0

    def create(self, order_id, plan):
        self.order = order_id
        return "sub_demo"

    def current(self, subscription_id):
        assert subscription_id == "sub_demo"
        self.reads += 1
        return Snapshot(self.order, self.status, self.end)


@pytest.fixture
def db_path(tmp_path) -> Path:
    return tmp_path / "billing.sqlite3"


@pytest.fixture
def sandbox():
    return Sandbox()


@pytest.fixture
def app(db_path, sandbox):
    return build_app(db_path, sandbox, SECRET)


@pytest.fixture
def client(app):
    with TestClient(app) as browser:
        browser.get("/api/session")
        yield browser


def purchase(client, plan="mensal"):
    response = client.post("/api/checkout", json={"plan": plan})
    assert response.status_code == 202, response.text


def send_event(
    client,
    eid="evt_first",
    kind="invoice.paid",
    obj=None,
    *,
    live=False,
    secret=SECRET,
    timestamp=None,
):
    if obj is None:
        obj = {"id": "in_demo", "parent": {"subscription_details": {"subscription": "sub_demo"}}}
    raw = json.dumps(
        {"id": eid, "object": "event", "type": kind, "livemode": live, "data": {"object": obj}}
    ).encode()
    stamp = int(time.time()) if timestamp is None else timestamp
    signature = hmac.new(secret.encode(), str(stamp).encode() + b"." + raw, hashlib.sha256)
    return client.post(
        "/webhooks/stripe",
        content=raw,
        headers={
            "Stripe-Signature": f"t={stamp},v1={signature.hexdigest()}",
            "Content-Type": "application/json",
        },
    )


def counts(path):
    with connection(path) as db:
        return (
            db.execute("SELECT count(*) FROM orders").fetchone()[0],
            db.execute("SELECT count(*) FROM processed_events").fetchone()[0],
        )
