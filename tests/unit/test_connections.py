"""Connections as they really are: over sockets, with threads, tasks and processes."""

import asyncio
import contextlib
import json
import multiprocessing
import socket
import threading
import time
import webbrowser

import anyio
import httpx
import pytest

from slonbase import AsyncSlonbase, Slonbase, SlonbaseError
from slonbase._async import realtime as async_realtime
from slonbase._sse import EventParser
from slonbase._sync import realtime


class Server:
    """Answers each request with the number of its connection, and each stream with ``stream``."""

    def __init__(self):
        self.listener = socket.create_server(("127.0.0.1", 0), backlog=500)
        self.url = f"http://127.0.0.1:{self.listener.getsockname()[1]}"
        self.connections = 0
        self.streams = 0
        self.refuse = 0
        self.stopped = threading.Event()
        threading.Thread(target=self.accept, daemon=True).start()

    def stream(self, send, number):
        self.stopped.wait()

    def accept(self):
        while not self.stopped.is_set():
            try:
                connection, _ = self.listener.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self.serve, args=(connection, self.connections), daemon=True).start()

    def serve(self, connection, number):
        # (a client that goes away may do so at any time)
        with connection, contextlib.suppress(ConnectionError):
            file = connection.makefile("rb")
            while line := file.readline():
                length = 0
                while (header := file.readline().strip().lower()) != b"":
                    if header.startswith(b"content-length:"):
                        length = int(header.split(b":")[1])
                file.read(length)
                if line.startswith(b"GET /api/realtime"):
                    return self.events(connection)
                body = json.dumps({"id": "r", "connection": number}).encode()
                connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))

    def events(self, connection):
        def send(name, data):
            connection.sendall(f"event:{name}\ndata:{json.dumps(data)}\n\n".encode())

        self.streams += 1
        number = self.streams
        if self.refuse:
            self.refuse -= 1
            connection.sendall(b"HTTP/1.1 503 Busy\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            return
        connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n")
        try:
            send("PB_CONNECT", {"clientId": f"c{number}"})
            self.stream(send, number)
        except OSError:
            pass


@pytest.fixture
def server():
    server = Server()
    yield server
    server.stopped.set()
    server.listener.close()


def count(server, interval=0.1):
    """Streams that count, on from where the last one ended."""
    server.next = 1

    def stream(send, _):
        while not server.stopped.wait(interval):
            send("custom/a", server.next)
            server.next += 1

    server.stream = stream


def child(sb, queue):
    queue.put([sb.collection("a").get_one("r")["connection"] for _ in range(3)])


@pytest.mark.skipif("fork" not in multiprocessing.get_all_start_methods(), reason="no fork here")
@pytest.mark.filterwarnings("ignore:.*fork:DeprecationWarning")
def test_a_forked_process_has_connections_of_its_own(server):
    with Slonbase(server.url) as sb, sb.with_options(timeout=5) as other:
        assert sb.collection("a").get_one("r")["connection"] == 1
        assert other.collection("a").get_one("r")["connection"] == 1
        fork = multiprocessing.get_context("fork")
        queue = fork.SimpleQueue()
        for client in (sb, other):
            process = fork.Process(target=child, args=(client, queue))
            process.start()
            process.join(10)
            seen = queue.get()
            assert len(set(seen)) == 1
            assert seen[0] != 1
        assert sb.collection("a").get_one("r")["connection"] == 1, "the first process keeps its own"


def test_one_client_in_two_event_loops(server):
    sb = AsyncSlonbase(server.url)

    async def get():
        return (await sb.collection("a").get_one("r"))["connection"]

    assert [asyncio.run(get()), asyncio.run(get())] == [1, 2]


def test_waiting_with_a_timeout_loses_no_event(server):
    count(server)

    async def run():
        seen = []
        async with AsyncSlonbase(server.url) as sb, sb.topic("a").subscribe() as events:
            while len(seen) < 6:
                # (it is another TimeoutError before Python 3.11)
                with contextlib.suppress(asyncio.TimeoutError):
                    seen.append(await asyncio.wait_for(anext(events), 0.03))
        return seen

    assert asyncio.run(run()) == [1, 2, 3, 4, 5, 6]
    assert server.streams == 1


def test_cancelled_while_it_reconnects(server):
    server.stream = lambda send, number: number > 1 and (send("custom/a", "back"), server.stopped.wait())
    told = []

    async def run():
        async with (
            AsyncSlonbase(server.url) as sb,
            sb.topic("a").subscribe(on_reconnect=lambda: told.append(1)) as events,
        ):
            server.refuse = 1
            while True:
                try:
                    return await asyncio.wait_for(anext(events), 0.02)
                except asyncio.TimeoutError:
                    pass

    assert asyncio.run(asyncio.wait_for(run(), 10)) == "back"
    assert told == [1]


def count_open(server):
    """Streams that write until their connection is closed, and what is open: these, and all connections."""
    server.open, server.connected = set(), set()
    serve = server.serve

    def counted(connection, number):
        server.connected.add(number)
        try:
            serve(connection, number)
        finally:
            server.connected.discard(number)

    def stream(send, number):
        server.open.add(number)
        try:
            while not server.stopped.wait(0.01):
                send("custom/b", 0)
        finally:
            server.open.discard(number)

    server.serve, server.stream = counted, stream


async def none_left(numbers):
    for _ in range(100):
        if not numbers:
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"{len(numbers)} are still open")


async def read(events):
    async with events:
        async for _ in events:
            pass


def test_no_connection_stays_open_however_it_ends(server, monkeypatch):
    count_open(server)
    monkeypatch.setattr(async_realtime, "FIRST_RETRY", 0.01)

    async def main():
        async with AsyncSlonbase(server.url) as sb:
            # by a cancel scope, which cancels at every `await`
            for i in range(20):
                with anyio.move_on_after(0.02 + i / 1000):
                    await read(sb.topic("a").subscribe())
            await none_left(server.open)
            # by a task that is cancelled while another one closes it, and by several at once
            subscriptions = [sb.topic("a").subscribe() for _ in range(20)]
            loops = [asyncio.create_task(read(events)) for events in subscriptions]
            await asyncio.sleep(0.3)
            closing = [asyncio.create_task(events.aclose()) for events in subscriptions * 2]
            await asyncio.sleep(0)
            for loop in loops:
                loop.cancel()
            await asyncio.gather(*loops, *closing, return_exceptions=True)
            await none_left(server.open)

    asyncio.run(main())


def test_closing_a_client_while_cancelled(server):
    count_open(server)

    async def main():
        # a client for each visitor, who leaves
        clients = []
        for _ in range(20):
            with anyio.move_on_after(0.03):
                sb = AsyncSlonbase(server.url)
                clients.append(sb)
                async with sb:
                    await read(sb.topic("a").subscribe())
        await none_left(server.connected)
        # one client for several loops, which hear nothing
        server.stream = lambda *_: server.stopped.wait()
        before = server.streams
        sb = AsyncSlonbase(server.url)
        loops = [asyncio.create_task(read(sb.topic("a").subscribe())) for _ in range(10)]
        while server.streams < before + 10:
            await asyncio.sleep(0.01)
        with anyio.CancelScope() as scope:
            scope.cancel()
            await sb.aclose()
        await asyncio.wait_for(asyncio.gather(*loops), 5)

    asyncio.run(asyncio.wait_for(main(), 20))


def test_a_subscription_that_fails_to_close_keeps_no_other_open(server, monkeypatch):
    count_open(server)
    sb = Slonbase(server.url)
    first, second = sb.topic("a").subscribe(), sb.topic("b").subscribe()
    first.__enter__()
    second.__enter__()

    def fail():
        raise RuntimeError("a bug")

    monkeypatch.setattr(first, "close", fail)
    monkeypatch.setattr(second, "close", fail)
    with pytest.raises(RuntimeError, match="a bug"):
        sb.close()
    asyncio.run(none_left(server.connected))


def test_cancelled_in_on_reconnect(server):
    count_open(server)
    stream, server.stream = server.stream, lambda send, number: number > 1 and stream(send, number)

    async def main():
        async with AsyncSlonbase(server.url) as sb:
            called = asyncio.Event()

            async def load():
                called.set()
                await asyncio.sleep(60)

            with anyio.CancelScope() as scope:
                loop = asyncio.ensure_future(called.wait())
                loop.add_done_callback(lambda _: scope.cancel())
                await read(sb.topic("a").subscribe(on_reconnect=load))
            assert called.is_set()
            await none_left(server.open)

    asyncio.run(asyncio.wait_for(main(), 10))


@pytest.mark.parametrize("kind", ["threads", "tasks"])
def test_closing_a_client_whose_loops_reconnect(server, kind, monkeypatch):
    monkeypatch.setattr(realtime, "FIRST_RETRY", 0.01)
    monkeypatch.setattr(async_realtime, "FIRST_RETRY", 0.01)
    server.stream = lambda *_: None
    errors = []

    def loop(sb):
        try:
            with sb.topic("a").subscribe() as events:
                for _ in events:
                    pass
        except Exception as error:
            errors.append(error)

    async def main():
        sb = AsyncSlonbase(server.url, retries=0)
        loops = [asyncio.create_task(read(sb.topic("a").subscribe())) for _ in range(40)]
        await asyncio.sleep(0.4)
        await sb.aclose()
        errors.extend(filter(None, await asyncio.gather(*loops, return_exceptions=True)))

    if kind == "tasks":
        asyncio.run(main())
    else:
        sb = Slonbase(server.url, retries=0)
        threads = [threading.Thread(target=loop, args=(sb,)) for _ in range(40)]
        for thread in threads:
            thread.start()
        time.sleep(0.4)
        sb.close()
        for thread in threads:
            thread.join(10)
    assert errors == []


def test_reading_in_on_reconnect(server):
    server.stream = lambda *_: None
    refused = pytest.raises(RuntimeError, match="on_reconnect")
    with Slonbase(server.url) as sb, sb.topic("a").subscribe(on_reconnect=lambda: next(events)) as events, refused:
        next(events)

    async def main():
        sb = AsyncSlonbase(server.url)
        async with sb, sb.topic("a").subscribe(on_reconnect=lambda: anext(events)) as events:
            with pytest.raises(RuntimeError, match="on_reconnect"):
                await anext(events)

    asyncio.run(asyncio.wait_for(main(), 10))


def test_many_subscriptions_leave_room_for_requests(server):
    with Slonbase(server.url, timeout=5) as sb:
        open_ones = [sb.topic("a").subscribe().__enter__() for _ in range(110)]
        assert sb.collection("a").get_one("r").id == "r"
        assert len(open_ones) == server.streams == 110


def test_a_stream_may_be_silent_for_longer_than_a_request(server):
    server.stream = lambda send, _: (time.sleep(0.6), send("custom/a", "late"))
    with Slonbase(server.url, timeout=0.2) as sb, sb.topic("a").subscribe() as events:
        assert next(events) == "late"
    assert server.streams == 1

    async def run():
        async with AsyncSlonbase(server.url, timeout=0.2) as sb, sb.topic("a").subscribe() as events:
            return await anext(events)

    assert asyncio.run(run()) == "late"
    assert server.streams == 2


@pytest.mark.parametrize("state", ["reading", "reconnecting"])
@pytest.mark.parametrize("whose", ["subscription", "client"])
def test_closing_ends_a_loop_in_another_thread(server, state, whose, monkeypatch):
    if state == "reconnecting":
        server.stream = lambda send, _: None
        monkeypatch.setattr(realtime, "FIRST_RETRY", 8)
        monkeypatch.setattr(async_realtime, "FIRST_RETRY", 8)
    result = []

    def loop(events):
        try:
            result.append(list(events))
        except Exception as error:
            result.append(error)

    sb = Slonbase(server.url)
    events = sb.topic("a").subscribe().__enter__()
    thread = threading.Thread(target=loop, args=(events,), daemon=True)
    thread.start()
    time.sleep(0.2)
    (events if whose == "subscription" else sb).close()
    thread.join(2)
    assert result == [[]]
    sb.close()

    async def run():
        async with AsyncSlonbase(server.url) as sb:
            events = await sb.topic("a").subscribe().__aenter__()

            async def loop():
                return [event async for event in events]

            task = asyncio.ensure_future(loop())
            await asyncio.sleep(0.2)
            await (events if whose == "subscription" else sb).aclose()
            return await asyncio.wait_for(task, 1)

    assert asyncio.run(run()) == []


def test_a_subscription_is_for_once(server):
    count(server)
    with Slonbase(server.url) as sb:
        events = sb.topic("a").subscribe()
        with events:
            assert next(events) == 1
        with pytest.raises(SlonbaseError, match="ended"), events:
            pass
        events = sb.topic("a").subscribe()
        events.close()
        with events:
            assert list(events) == [], "closed by another before it began"


def test_a_closed_client(server):
    sb = Slonbase(server.url)
    sb.collection("a").get_one("r")
    sb.close()
    with pytest.raises(RuntimeError, match="closed"):
        sb.collection("a").get_one("r")


class Streams:
    """A client whose streams are ``answers``, one after another, and what it waits between them."""

    def __init__(self, monkeypatch, *answers):
        self.waited = []
        self.answers = list(answers)
        monkeypatch.setattr(realtime, "sleep", self.waited.append)
        monkeypatch.setattr(realtime.random, "uniform", lambda _, high: high)
        http = httpx.Client(transport=httpx.MockTransport(self.answer))
        self.sb = Slonbase("https://app.test", http_client=http)

    def answer(self, request):
        if request.method == "POST":
            return httpx.Response(204)
        answer = self.answers.pop(0)
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, content=iter(answer))


CONNECTED = b'event:PB_CONNECT\ndata:{"clientId":"c"}\n\n'


def test_the_pace_of_reconnecting(monkeypatch):
    cut = [[CONNECTED] for _ in range(4)]
    busy = httpx.Response(503, headers={"Retry-After": "30"})
    streams = Streams(monkeypatch, *cut, busy, [CONNECTED, b"event:custom/a\ndata:1\n\n"])
    with streams.sb.topic("a").subscribe() as events:
        assert next(events) == 1
    # (0.25, 0.5, 1, 2, and the 30 the server asks for)
    assert sum(streams.waited) == pytest.approx(33.75)
    assert max(streams.waited) <= 0.25


def test_events_that_cannot_be_read(monkeypatch):
    topic = "posts/*"
    broken = [f"event:{topic}\ndata:{data}\n\n".encode() for data in ("{", "[]", "{}", '{"action":"x","record":1}')]
    good = f'event:{topic}\ndata:{{"action":"create","record":{{"id":"r"}}}}\n\n'.encode()
    streams = Streams(monkeypatch, *([CONNECTED, data] for data in broken), [CONNECTED, good])
    with streams.sb.collection("posts").subscribe() as events:
        assert next(events).record.id == "r"
    streams = Streams(monkeypatch, [b"event:PB_CONNECT\ndata:[1]\n\n"])
    with pytest.raises(SlonbaseError), streams.sb.collection("posts").subscribe():
        pass


def test_an_error_of_on_reconnect(monkeypatch):
    event = b"event:custom/a\ndata:1\n\n"
    streams = Streams(monkeypatch, [CONNECTED], [CONNECTED, event])

    def load():
        raise SlonbaseError("no", status=403)

    with streams.sb.topic("a").subscribe(on_reconnect=load) as events:
        with pytest.raises(SlonbaseError, match="no"):
            next(events)
        assert next(events) == 1, "the subscription goes on"


def test_a_very_long_line():
    parser = EventParser()
    started = time.perf_counter()
    parser.feed(b"event:a\ndata:")
    for _ in range(4000):
        assert parser.feed(b"x" * 4096) == []
    [(name, data)] = parser.feed(b"\n\n")
    assert (name, len(data)) == ("a", 4000 * 4096)
    assert time.perf_counter() - started < 2


def test_no_web_browser(monkeypatch):
    monkeypatch.setattr(webbrowser, "open", lambda _: False)
    provider = {"name": "x", "authURL": "https://id.test/?r=", "codeVerifier": "v"}
    streams = Streams(monkeypatch, httpx.Response(200, json={"oauth2": {"providers": [provider]}}), [CONNECTED])
    with pytest.raises(SlonbaseError, match="open_url"):
        streams.sb.collection("users").auth_with_oauth2("x", webbrowser.open)


def test_the_address_of_a_provider(monkeypatch):
    provider = {"name": "x", "authURL": "file:///etc/hosts?r=", "codeVerifier": "v"}
    streams = Streams(monkeypatch, httpx.Response(200, json={"oauth2": {"providers": [provider]}}), [CONNECTED])
    opened = []
    with pytest.raises(SlonbaseError, match="address"):
        streams.sb.collection("users").auth_with_oauth2("x", opened.append)
    assert opened == []
