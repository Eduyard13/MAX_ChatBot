import asyncio
import json

import httpx
import pytest

from backend.max_api import UPDATES
from backend.ops import register_subscription

URL = "https://example.test/webhooks/max"
SUBSCRIPTION = {"url": URL, "update_types": UPDATES + ["another_event"]}
EMPTY = (200, {"subscriptions": []})
CREATED = (200, {"success": True})
FOUND = (200, {"subscriptions": [SUBSCRIPTION]})


def register(replies, requests):
    def respond(request):
        assert request.url.path == "/subscriptions"
        requests.append(request)
        status, body = replies.pop(0)
        return httpx.Response(status, json=body)

    async def run():
        async with httpx.AsyncClient(base_url="https://max.test", transport=httpx.MockTransport(respond)) as client:
            await register_subscription(client, URL, "test-secret")

    asyncio.run(run())


def test_subscription_posts_then_confirms(capsys):
    requests = []
    register([EMPTY, CREATED, FOUND], requests)
    assert [request.method for request in requests] == ["GET", "POST", "GET"]
    assert json.loads(requests[1].content) == {"url": URL, "secret": "test-secret", "update_types": UPDATES}
    output = capsys.readouterr().out
    assert "зарегистрирована" in output
    assert "test-secret" not in output


def test_existing_subscription_verified_without_post():
    requests = []
    register([FOUND], requests)
    assert [request.method for request in requests] == ["GET"]


@pytest.mark.parametrize(("replies", "match", "count"), [
    ([(200, {"subscriptions": [{"url": "https://other.test"}]})], "существующие", 1),
    ([(200, {"subscriptions": "invalid"})], "список подписок", 1),
    ([EMPTY, (403, {})], "HTTP 403", 2),
    ([EMPTY, (200, {"success": False})], "success", 2),
    ([EMPTY, (200, {"success": 1})], "success", 2),
    ([EMPTY, (200, {})], "success", 2),
    ([EMPTY, CREATED, EMPTY], "отсутствует", 3),
    ([EMPTY, CREATED, (200, {"subscriptions": [{"url": "https://other.test", "update_types": UPDATES}]})], "отсутствует", 3),
    ([EMPTY, CREATED, (200, {"subscriptions": [{"url": URL, "update_types": ["bot_started"]}]})], "отсутствует", 3),
])
def test_registration_cannot_claim_success(replies, match, count):
    requests = []
    with pytest.raises(SystemExit, match=match):
        register(replies, requests)
    assert len(requests) == count
