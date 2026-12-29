import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon import errors
from telethon import types as t

from tg_mcp import catalog, session
from tg_mcp.catalog import Catalog, Cooldown


def channel():
    return t.Channel(
        33,
        "Group",
        t.ChatPhotoEmpty(),
        None,
        access_hash=12345,
        username="demo",
        forum=True,
        megagroup=True,
    )


class Fake:
    def __init__(self):
        self.reads = 0

    async def iter_dialogs(self, limit):
        self.reads += 1
        yield SimpleNamespace(entity=t.User(44, first_name="Personal"))
        yield SimpleNamespace(entity=channel(), message="Secret body")


async def test_shared_snapshot_no_messages_and_expiration(monkeypatch):
    fake = Fake()
    state = {}
    c = Catalog(state, AsyncMock(return_value=fake))
    assert len((await c.chats("group", 10, False))["chats"]) == 1
    raw = json.dumps(state)
    assert "Secret body" not in raw and "Personal" not in raw
    again = Catalog(json.loads(raw), AsyncMock(return_value=fake))
    assert (await again.resolve(33)).access_hash == 12345
    assert (await again.resolve("demo")).channel_id == 33
    assert (await again.chats("Demo", 1, False))["chats"]
    again.connect.assert_not_awaited()
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + catalog.TTL + 1)
    await again.chats("Demo", 1, False)
    assert fake.reads == 2


async def test_public_refs_and_topic_cache():
    api = AsyncMock(
        side_effect=[
            t.contacts.ResolvedPeer(t.PeerChannel(33), [channel()], []),
            t.messages.ForumTopics(0, [], [], [channel()], [], 0),
        ]
    )
    state = {}
    first = Catalog(state, AsyncMock(return_value=api))
    await first.topics("@demo", "", 10)
    second = Catalog(json.loads(json.dumps(state)), AsyncMock())
    assert (await second.resolve(33)).access_hash == 12345
    assert (await second.topics("demo", "", 10))["topics"] == []
    second.connect.assert_not_awaited()


@pytest.mark.parametrize("failure", [errors.FloodWaitError, errors.FloodPremiumWaitError])
async def test_shared_flood_wait(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(session, "data_dir", lambda: tmp_path)
    await asyncio.to_thread(session.profile_path().touch)
    monkeypatch.setattr(session, "load", lambda: {"session": "fake"})
    snapshot = {}
    monkeypatch.setattr(session, "read_protected", lambda path: snapshot)
    monkeypatch.setattr(session, "write_protected", lambda path, v: snapshot.update(v))
    with pytest.raises(Cooldown):
        async with catalog.request() as c:
            c.put("dialogs", ([], 0, False))
            raise failure(None, capture=42)
    async with catalog.request() as c:
        assert not (await c.chats("demo", 10, False))["chats"]
        with pytest.raises(Cooldown):
            await c.api()
    monkeypatch.setattr(session, "load", lambda: {"session": "another"})
    async with catalog.request() as c:
        assert c.read("dialogs") is None


async def test_exclusion(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "data_dir", lambda: tmp_path)
    entered = asyncio.Event()

    async def contender():
        async with session.exclusive():
            entered.set()

    async with session.exclusive():
        task = asyncio.create_task(contender())
        await asyncio.sleep(0.05)
        assert not entered.is_set()
    await asyncio.wait_for(task, 2)
    assert entered.is_set()


async def test_complete_directory_matches_another_topic_query_locally():
    c = Catalog({}, AsyncMock())
    c.put("id:33", {"hash": 12345, "names": ["demo"]})
    c.put(
        "topics:-1000000000033:all",
        [{"title": "Python async", "id": 33}, {"title": "Music", "id": 1}],
    )
    result = await c.topics("@demo", "ASYNC", 10)
    assert [t["id"] for t in result["topics"]] == [33]
    c.connect.assert_not_awaited()


async def test_public_results_reused_across_limits():
    api = AsyncMock(return_value=t.contacts.Found([], [t.PeerChannel(33)], [channel()], []))
    c = Catalog({}, AsyncMock(return_value=api))
    c.put("dialogs", ([], 0, False))
    assert (await c.chats("demo", 5, True))["chats"][0]["ref"] == "@demo"
    assert (await c.chats("@Demo", 10, True))["chats"][0]["ref"] == "@demo"
    assert (await c.resolve("@demo")).channel_id == 33
    assert api.await_count == 1
