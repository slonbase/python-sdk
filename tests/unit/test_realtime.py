import asyncio
import json

import httpx
import pytest

from slonbase import AsyncSlonbase, Message, RecordEvent, Slonbase, SlonbaseError
from slonbase._sse import EventParser


def event(name, data):
    return f"event:{name}\ndata:{json.dumps(data, ensure_ascii=False)}\n\n".encode()


CONNECTED = event("PB_CONNECT", {"clientId": "c1"})


class Server:
    """Answers each connection with the next of ``streams``, and keeps what was subscribed to."""

    def __init__(self, *streams, refuse=()):
        self.streams = list(streams)
        self.refuse = dict(refuse)
        self.subscribed = []
        http = httpx.Client(transport=httpx.MockTransport(self.answer))
        self.client = Slonbase("https://app.test", http_client=http, token="sb_key")

    def answer(self, request):
        if request.method == "GET":
            assert request.headers["accept"] == "text/event-stream"
            stream = self.streams.pop(0)
            if isinstance(stream, httpx.Response):
                return stream
            return httpx.Response(200, content=iter(stream))
        self.subscribed.append(json.loads(request.content))
        status = self.refuse.get(len(self.subscribed), 204)
        return httpx.Response(status, json={"message": "refused"} if status >= 400 else None)


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr("slonbase._sync.realtime.sleep", lambda _: None)


def test_the_parser_takes_any_pieces():
    text = "a\u2028b\x85c ü\n"
    stream = b": hello\nid: 1\n" + event("t", text) + b"event: x\r\ndata: 1\r\ndata:2\r\n\r\nevent:none\n\n"
    for size in (1, 2, 3, 7, 1000):
        parser = EventParser()
        events = [e for i in range(0, len(stream), size) for e in parser.feed(stream[i : i + size])]
        assert [events[0][0], json.loads(events[0][1]), events[1]] == ["t", text, ("x", "1\n2")]
        assert len(events) == 2


def test_events_of_a_collection():
    key = "posts/*?options=%7B%22query%22%3A%7B%22filter%22%3A%22a%20%3D%201%22%2C%22expand%22%3A%22x%2Cy%22%7D%7D"
    change = {"action": "create", "record": {"id": "a", "expand": {"x": {"id": "b"}}}}
    server = Server([CONNECTED, event("other/*", {}) + event(key, change), event(key, {**change, "action": "delete"})])
    with server.client.collection("posts").subscribe(filter="a = 1", expand=["x", "y"]) as events:
        assert server.subscribed == [{"clientId": "c1", "subscriptions": [key]}]
        first = next(events)
        assert first == RecordEvent("create", change["record"])
        assert first.record.expand.x.id == "b"
        assert next(events).action == "delete"
    assert list(events) == []


def test_a_lost_connection_comes_back():
    message = event("custom/room", {"n": 1})
    unavailable = httpx.Response(503)
    server = Server([CONNECTED, message], unavailable, [b"half"], [CONNECTED, message, message])
    back = []
    with server.client.topic("room").subscribe(on_reconnect=lambda: back.append(1)) as messages:
        assert [next(messages) for _ in range(3)] == [{"n": 1}] * 3
    assert back == [1]
    assert len(server.subscribed) == 2


def test_a_refused_subscription_is_an_error():
    server = Server([CONNECTED], refuse={1: 403})
    with pytest.raises(SlonbaseError) as error, server.client.collection("posts").subscribe():
        pass
    assert error.value.status == 403

    # also when the connection comes back, but not the loss of the new connection itself
    server = Server([CONNECTED], [CONNECTED], [CONNECTED], refuse={2: 404, 3: 403})
    with server.client.realtime.subscribe("posts/*") as messages:
        with pytest.raises(SlonbaseError) as error:
            next(messages)
        assert error.value.status == 403
        assert list(messages) == []

    server = Server(httpx.Response(429, json={"message": "Too many."}))
    with pytest.raises(SlonbaseError, match="Too many"):
        next(server.client.realtime.subscribe("posts/*"))


def test_several_topics():
    server = Server([CONNECTED, event("posts/*", {"action": "x"}) + event("custom/a", [1])])
    with server.client.realtime.subscribe("posts/*", "custom/a") as messages:
        assert [next(messages), next(messages)] == [Message("posts/*", {"action": "x"}), Message("custom/a", [1])]


def test_topics_need_a_name():
    sb = Server().client
    calls = [sb.realtime.subscribe, lambda: sb.topic("a?options=x"), lambda: sb.collection("posts").subscribe("")]
    for subscribe in calls:
        with pytest.raises(ValueError, match="topic"):
            subscribe()


def test_the_async_client_awaits_on_reconnect():
    streams = [[CONNECTED], [CONNECTED, event("custom/a", 1)]]
    back = []

    async def content(parts):
        for part in parts:
            yield part

    async def answer(request):
        if request.method == "POST":
            return httpx.Response(204)
        return httpx.Response(200, content=content(streams.pop(0)))

    async def reload():
        await asyncio.sleep(0)
        back.append(1)

    async def run():
        http = httpx.AsyncClient(transport=httpx.MockTransport(answer))
        sb = AsyncSlonbase("https://app.test", http_client=http)
        async with sb, sb.topic("a").subscribe(on_reconnect=reload) as messages:
            async for message in messages:
                assert (message, back) == (1, [1])
                break

    asyncio.run(run())
