"""Exercita a serialização e os objetos do SDK. Somente o transporte HTTP é substituído."""

import json
from urllib.parse import parse_qs, urlsplit

import pytest
from requests import Response, Session

from hermes.catalog import PLANS
from hermes.providers import StripeProvider


def install_transport(monkeypatch, reply):
    calls = []

    def send(_, request, **kwargs):
        url = urlsplit(request.url)
        assert url.hostname == "api.stripe.com"
        assert request.headers["Stripe-Version"] == "2025-08-27.basil"
        body = parse_qs(request.body or url.query)
        calls.append((url.path, body, request.headers.get("Idempotency-Key")))
        payload = reply(url.path, body)
        response = Response()
        response.status_code = 200
        response._content = json.dumps(payload).encode()
        return response

    monkeypatch.setattr(Session, "send", send)
    return calls


@pytest.mark.parametrize("plan", PLANS)
def test_sdk_sends_fixed_test_method_and_recurring_price(monkeypatch, plan):
    replies = {
        "/v1/customers": {"id": "cus_demo", "object": "customer"},
        "/v1/payment_methods/pm_card_visa/attach": {
            "id": "pm_attached",
            "object": "payment_method",
        },
        "/v1/subscriptions": {"id": "sub_demo", "object": "subscription"},
    }
    calls = install_transport(monkeypatch, lambda path, _: replies[path])
    provider = StripeProvider("sk_test_fictional", "prod_demo")
    for _ in range(2):
        assert provider.create("order1", plan) == "sub_demo"
    assert calls[:3] == calls[3:]
    assert len({key for _, _, key in calls}) == 3
    assert calls[1][1]["customer"] == ["cus_demo"]
    params = calls[2][1]
    price = "items[0][price_data]"
    assert params[price + "[currency]"] == ["brl"]
    assert params[price + "[unit_amount]"] == [str(PLANS[plan].cents)]
    assert params[price + "[recurring][interval_count]"] == [str(PLANS[plan].months)]
    assert params["metadata[order_id]"] == ["order1"]
    assert params["metadata[application]"] == ["hermes"]
    assert params["default_payment_method"] == ["pm_attached"]


def subscription():
    return {
        "id": "sub_demo",
        "object": "subscription",
        "status": "active",
        "livemode": False,
        "metadata": {"application": "hermes", "order_id": "order1", "plan": "mensal"},
        "latest_invoice": {
            "id": "in_demo",
            "object": "invoice",
            "status": "paid",
            "amount_paid": 3900,
            "lines": {
                "object": "list",
                "data": [
                    {
                        "id": "il_demo",
                        "object": "line_item",
                        "period": {"end": 100},
                        "parent": {
                            "subscription_item_details": {
                                "subscription_item": "si_demo",
                                "proration": False,
                            }
                        },
                    }
                ],
            },
        },
        "items": {
            "object": "list",
            "data": [
                {
                    "id": "si_demo",
                    "object": "subscription_item",
                    "current_period_end": 200,
                    "price": {
                        "object": "price",
                        "product": "prod_demo",
                        "currency": "brl",
                        "unit_amount": 3900,
                        "recurring": {"interval": "month", "interval_count": 1},
                    },
                }
            ],
        },
    }


@pytest.mark.parametrize(
    ("case", "expected_end"),
    [
        ("paid", 100),
        ("unpaid", None),
        ("wrong_product", None),
        ("other_item", None),
        ("partial", None),
        ("canceled", None),
        ("proration", None),
    ],
)
def test_current_access_requires_matching_paid_period(monkeypatch, case, expected_end):
    sub = subscription()
    match case:
        case "unpaid":
            sub["latest_invoice"]["status"] = "open"
        case "wrong_product":
            sub["items"]["data"][0]["price"]["product"] = "prod_other"
        case "other_item":
            sub["latest_invoice"]["lines"]["data"][0]["parent"] = None
        case "partial":
            sub["latest_invoice"]["amount_paid"] = 1
        case "canceled":
            sub["status"] = "canceled"
        case "proration":
            sub["latest_invoice"]["lines"]["data"][0]["parent"]["subscription_item_details"][
                "proration"
            ] = True
    calls = install_transport(monkeypatch, lambda *_: sub)
    provider = StripeProvider("sk_test_fictional", "prod_demo")
    snapshot = provider.current("sub_demo")
    assert snapshot.order_id == "order1"
    assert snapshot.paid_until == expected_end
    assert calls[0][0] == "/v1/subscriptions/sub_demo"
    assert "latest_invoice" in calls[0][1]["expand[0]"]


@pytest.mark.parametrize("foreign", ["live", "other_app"])
def test_ignores_unrelated_subscription(monkeypatch, foreign):
    sub = subscription()
    if foreign == "live":
        sub["livemode"] = True
    else:
        sub["metadata"]["application"] = "other"
    install_transport(monkeypatch, lambda *_: sub)
    assert StripeProvider("sk_test_fictional", "prod_demo").current("sub_demo") is None


def test_recognizes_subscription_created_before_rename(monkeypatch):
    sub = subscription()
    sub["metadata"]["application"] = "orbita"
    install_transport(monkeypatch, lambda *_: sub)
    snapshot = StripeProvider("sk_test_fictional", "prod_demo").current("sub_demo")
    assert snapshot.paid_until == 100
