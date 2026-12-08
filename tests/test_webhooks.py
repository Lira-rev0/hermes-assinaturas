import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest
from conftest import counts, purchase, send_event
from fastapi.testclient import TestClient

from hermes import billing
from hermes.db import connection
from hermes.providers import Snapshot


@pytest.mark.parametrize("cookie_name", ["hermes_demo", "orbita_demo"])
def test_browser_closed_then_payment_and_lost_ack(app, db_path, sandbox, cookie_name):
    with TestClient(app) as first:
        first.get("/api/session")
        cookie = first.cookies.get("hermes_demo")
        purchase(first)
        assert first.get("/api/library").status_code == 403
    # O primeiro cliente já foi fechado. O Stripe usa sua própria conexão sem cookie.
    with TestClient(app) as stripe:
        assert send_event(stripe).status_code == 200
        assert send_event(stripe).status_code == 200
        assert stripe.get("/api/library").status_code == 401
    with TestClient(app) as returning:
        returning.cookies.set(cookie_name, cookie)
        assert len(returning.get("/api/library").json()["lessons"]) == 3
        assert returning.get("/api/session").json()["subscription"]["paid_until"] == sandbox.end
    assert counts(db_path) == (1, 1)
    assert sandbox.reads == 1


def test_renewal_and_distinct_notifications_for_same_payment(client, db_path, sandbox):
    purchase(client)
    assert send_event(client).status_code == 200
    assert (
        send_event(
            client, "evt_same_payment", "customer.subscription.updated", {"id": "sub_demo"}
        ).status_code
        == 200
    )
    assert client.get("/api/session").json()["subscription"]["paid_until"] == sandbox.end
    sandbox.end += 31 * 86400
    assert send_event(client, "evt_renewal").status_code == 200
    assert client.get("/api/session").json()["subscription"]["paid_until"] == sandbox.end
    assert counts(db_path) == (1, 3)


def test_old_paid_arriving_after_cancel_does_not_reopen(client, sandbox):
    purchase(client)
    assert send_event(client).status_code == 200
    sandbox.status, sandbox.end = "canceled", None
    assert (
        send_event(
            client, "evt_cancel", "customer.subscription.deleted", {"id": "sub_demo"}
        ).status_code
        == 200
    )
    assert send_event(client, "evt_delayed_paid").status_code == 200
    assert client.get("/api/session").json()["subscription"]["status"] == "canceled"
    assert client.get("/api/library").status_code == 403


def test_failed_renewal_keeps_only_unexpired_paid_time(client, sandbox, db_path):
    purchase(client)
    assert send_event(client).status_code == 200
    paid = sandbox.end
    sandbox.status, sandbox.end = "past_due", None
    assert send_event(client, "evt_failed", "invoice.payment_failed").status_code == 200
    assert client.get("/api/session").json()["subscription"]["paid_until"] == paid
    assert client.get("/api/library").status_code == 200
    with connection(db_path, write=True) as db:
        db.execute("UPDATE orders SET paid_until = ?", (int(time.time()) - 1,))
    assert client.get("/api/library").status_code == 403


def test_event_before_checkout_response(client, sandbox, monkeypatch, db_path):
    create = sandbox.create

    def early_notification(order_id, plan):
        sub = create(order_id, plan)
        assert send_event(client).status_code == 200
        return sub

    monkeypatch.setattr(sandbox, "create", early_notification)
    purchase(client)
    assert client.get("/api/library").status_code == 200
    assert counts(db_path) == (1, 1)


def test_transaction_rolls_back_event_marker_on_database_failure(client, db_path):
    purchase(client)
    with connection(db_path, write=True) as db:
        db.execute("""CREATE TRIGGER fail_update BEFORE UPDATE OF revision ON orders
                      BEGIN SELECT RAISE(ABORT, 'injected failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="injected failure"):
        send_event(client)
    assert counts(db_path) == (1, 0)
    assert client.get("/api/library").status_code == 403
    with connection(db_path, write=True) as db:
        db.execute("DROP TRIGGER fail_update")
    assert send_event(client).status_code == 200
    assert counts(db_path) == (1, 1)


def test_simultaneous_duplicate_commits_once(client, sandbox, db_path, monkeypatch):
    purchase(client)
    barrier = Barrier(2)
    current = sandbox.current

    def concurrent_read(sub):
        state = current(sub)
        barrier.wait(timeout=5)
        return state

    monkeypatch.setattr(sandbox, "current", concurrent_read)
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda _: send_event(client), range(2)))
    assert [response.status_code for response in responses] == [200, 200]
    assert counts(db_path) == (1, 1)
    with connection(db_path) as db:
        assert db.execute("SELECT revision, paid_until FROM orders").fetchone()[:] == (
            1,
            sandbox.end,
        )


def test_slow_old_read_cannot_overwrite_new_read(client, sandbox, db_path, monkeypatch):
    purchase(client)
    reading, release = Event(), Event()
    current = sandbox.current

    def slow_first(sub):
        if not reading.is_set():
            reading.set()
            assert release.wait(5)
            return Snapshot(sandbox.order, "active", int(time.time()) + 3600)
        return current(sub)

    monkeypatch.setattr(sandbox, "current", slow_first)
    with ThreadPoolExecutor(1) as pool:
        old = pool.submit(send_event, client, "evt_slow")
        try:
            assert reading.wait(5)
            sandbox.status, sandbox.end = "canceled", None
            assert send_event(client, "evt_new").status_code == 200
        finally:
            release.set()
        assert old.result().status_code == 503
    assert counts(db_path) == (1, 1)
    assert send_event(client, "evt_slow").status_code == 200
    assert counts(db_path) == (1, 2)
    assert client.get("/api/library").status_code == 403


@pytest.mark.parametrize(
    "options",
    [
        {"live": True},
        {"secret": "incorrect"},
        {"timestamp": 1},
    ],
)
def test_reject_invalid_events(client, db_path, options):
    purchase(client)
    assert send_event(client, **options).status_code == 400
    assert counts(db_path) == (1, 0)


def test_external_subscription_or_standalone_invoice_ignored(client, db_path, sandbox):
    purchase(client)
    sandbox.order = "another-app"
    assert send_event(client).status_code == 200
    assert send_event(client, "evt_standalone", obj={"id": "in_misc"}).status_code == 200
    assert send_event(client, "evt_other", "customer.created", {"id": "cus_1"}).status_code == 200
    assert counts(db_path) == (1, 0)


def test_backward_compatible_invoice_reference():
    event = {"id": "evt_old", "type": "invoice.paid", "data": {"object": {"subscription": "sub_1"}}}
    assert billing.notification(event).subscription_id == "sub_1"
