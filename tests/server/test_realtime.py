"""Realtime against a real server, also over a connection that is cut."""

import asyncio
import os
import socket
import threading
import time
from contextlib import suppress

import pytest

from slonbase import AsyncSlonbase, Slonbase

URL = os.environ["TEST_URL"]
TEXT = {"name": "title", "type": "text"}


@pytest.fixture
def proxy():
    """The server through a port of its own, whose connections ``cut()`` ends."""
    listener = socket.create_server(("127.0.0.1", 0))
    target = URL.removeprefix("http://").split(":")
    connections = []

    def copy(source, sink):
        with suppress(OSError):
            while data := source.recv(65536):
                sink.sendall(data)
        for end in (source, sink):
            with suppress(OSError):
                end.shutdown(socket.SHUT_RDWR)

    def accept():
        with suppress(OSError):
            while True:
                near = listener.accept()[0]
                far = socket.create_connection((target[0], int(target[1])))
                connections.extend([near, far])
                for pair in ((near, far), (far, near)):
                    threading.Thread(target=copy, args=pair, daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()

    class Proxy:
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"

        def cut(self):
            for connection in connections:
                with suppress(OSError):
                    connection.shutdown(socket.SHUT_RDWR)
            connections.clear()

    yield Proxy()
    listener.close()


def test_changes_of_records(sb, make):
    name = make("posts", [TEXT, {"name": "n", "type": "number"}])
    posts = sb.collection(name)
    with posts.subscribe(filter="n > 1", fields="id,title") as events:
        posts.create({"title": "no", "n": 1})
        record = posts.create({"title": "line\u2028separator", "n": 2})
        event = next(events)
        assert (event.action, dict(event.record)) == ("create", {"id": record.id, "title": "line\u2028separator"})
        with posts.subscribe(record.id) as one:
            posts.update(record.id, {"title": "new"})
            assert next(one).record.title == next(events).record.title == "new"
            posts.delete(record.id)
            assert next(one).action == next(events).action == "delete"


def test_topics_and_several_at_once(root, sb, make):
    root.settings.update({"realtime": {"topics": [{"name": "room-*", "rule": ""}]}})
    name = make("posts", [TEXT])
    with (
        sb.topic("room-1").subscribe() as room,
        sb.realtime.subscribe("custom/room-1", f"{name}/*") as both,
    ):
        sb.send("/test-publish/room-2", method="POST")
        sb.send("/test-publish/room-1", method="POST")
        assert next(room) == {"to": "room-1"}
        first = next(both)
        assert (first.topic, first.data) == ("custom/room-1", {"to": "room-1"})
        sb.collection(name).create({"title": "x"})
        second = next(both)
        assert (second.topic, second.data["record"]["title"]) == (f"{name}/*", "x")


def test_a_cut_connection_comes_back(sb, make, proxy):
    name = make("posts", [TEXT])
    back = threading.Event()
    with Slonbase(proxy.url) as far, far.collection(name).subscribe(on_reconnect=back.set) as events:
        seen = []
        reader = threading.Thread(target=lambda: seen.extend(e.record.title for e in events))
        reader.start()
        sb.collection(name).create({"title": "before"})
        deadline = time.monotonic() + 10
        while not seen and time.monotonic() < deadline:
            time.sleep(0.01)
        proxy.cut()
        assert back.wait(10)
        sb.collection(name).create({"title": "after"})
        while len(seen) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        # another thread ends the loop, at once
        started = time.monotonic()
        events.close()
        reader.join(5)
        assert not reader.is_alive()
        assert time.monotonic() - started < 2
    assert seen == ["before", "after"]


def test_asyncio(root, make, proxy):
    name = make("posts", [TEXT])

    async def run():
        async with AsyncSlonbase(proxy.url) as sb:
            posts = sb.collection(name)
            back = asyncio.Event()
            seen = []
            subscription = posts.subscribe(on_reconnect=back.set)

            async def listen():
                async for event in subscription:
                    seen.append(event.record.title)

            async def until(count):
                ends = time.monotonic() + 10
                while len(seen) < count:
                    assert time.monotonic() < ends
                    await asyncio.sleep(0.01)

            async with subscription:
                task = asyncio.create_task(listen())
                await asyncio.gather(*(posts.create({"title": str(n)}) for n in range(20)))
                await until(20)
                proxy.cut()
                await asyncio.wait_for(back.wait(), 10)
                await posts.create({"title": "after"})
                await until(21)
                await subscription.aclose()
                await asyncio.wait_for(task, 2)
            assert seen[-1] == "after"

            # cancelling the task that listens ends it too
            async def forever():
                async with posts.subscribe() as events:
                    async for _ in events:
                        pass

            task = asyncio.create_task(forever())
            await asyncio.sleep(0.2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())
