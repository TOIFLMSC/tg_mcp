import json
from contextlib import nullcontext
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from mcp.server.fastmcp.exceptions import ToolError
from telethon import TelegramClient, errors, functions
from telethon import types as t

from tg_mcp import server, session
from tg_mcp.catalog import Catalog, digest
from tg_mcp.client import ReadClient


def forbidden():
    return t.ChannelForbidden(22, 222, "Hidden", broadcast=True)


def channel(number):
    return t.Channel(number, "News", t.ChatPhotoEmpty(), None, access_hash=123)


@pytest.mark.parametrize("missing", [None, "hash", "min"])
async def test_archived_forbidden_dialog_through_telethon_and_public_search(monkeypatch, missing):
    blocked = forbidden()
    assert not hasattr(blocked, "username")
    chats = [channel(11), blocked, channel(33)]
    if missing:
        incomplete = channel(55)
        if missing == "hash":
            incomplete.access_hash = None
        else:
            incomplete.min = True
        chats.insert(1, incomplete)
    dialogs = [
        t.Dialog(t.PeerChannel(c.id), 1, 0, 0, 0, 0, 0, 0, None, folder_id=folder)
        for c, folder in zip(chats, [None] + [1] * (len(chats) - 1), strict=True)
    ]

    async def offline(self, request):
        if isinstance(request, functions.messages.GetDialogsRequest):
            assert request.folder_id is None
            return t.messages.Dialogs(dialogs, [], chats, [])
        assert isinstance(request, functions.contacts.SearchRequest)
        public = channel(44)
        public.username = "news"
        peers = [t.InputPeerEmpty(), t.InputPeerSelf(), *(t.PeerChannel(i) for i in (22, 44, 44))]
        return t.contacts.Found([], peers, [blocked, public], [])

    monkeypatch.setattr(TelegramClient, "__call__", offline)
    state = {}
    catalog = Catalog(state, AsyncMock(return_value=ReadClient(None, 1, "fake")))
    result = await catalog.chats("news", 10, True)
    assert result["dialogs_scanned"] == 3
    assert [c["ref"] for c in result["chats"]] == ["-1000000000011", "-1000000000033", "@news"]
    assert "Hidden" not in json.dumps(state) and "id:22" not in state["entries"]
    cached = Catalog(json.loads(json.dumps(state)), AsyncMock())
    assert await cached.chats("news", 10, True) == result
    assert (await cached.resolve(33)).channel_id == 33
    with pytest.raises(LookupError):
        await cached.resolve(22)
    cached.connect.assert_not_awaited()


@pytest.mark.parametrize("blocked", [False, True])
@pytest.mark.parametrize("revoked", [False, True])
async def test_incomplete_last_dialog_uses_matching_offset_and_keeps_next_page(
    monkeypatch, blocked, revoked
):
    date = datetime(2026, 1, 1, tzinfo=UTC)
    chats = [channel(i) for i in range(1, 101)]
    if blocked:
        chats[-1] = t.ChannelForbidden(100, 123, "Hidden", broadcast=True)
    else:
        chats[-1].access_hash = None

    def page(chats):
        dialogs = [t.Dialog(t.PeerChannel(c.id), c.id, 0, 0, 0, 0, 0, 0, None) for c in chats]
        messages = [t.Message(c.id, t.PeerChannel(c.id), date) for c in chats]
        return t.messages.DialogsSlice(101, dialogs, messages, chats, [])

    second = page([chats[-1], channel(101)])
    if revoked:
        second.chats.append(forbidden())
    rpc = AsyncMock(side_effect=[page(chats), second])
    monkeypatch.setattr(TelegramClient, "__call__", rpc)
    catalog = Catalog({}, AsyncMock(return_value=ReadClient(None, 1, "fake")))
    records, scanned, truncated = await catalog.directory()
    assert rpc.await_count == 2
    offset = rpc.await_args.args[0]
    assert offset.offset_peer == t.InputPeerChannel(99, 123)
    assert offset.offset_id == 99 and offset.offset_date == date
    assert scanned == 100 and not truncated
    assert [r["chat"]["id"] for r in records] == [
        -1000000000000 - i for i in [*range(1, 100), 101] if not (revoked and i == 22)
    ]


@pytest.fixture
def api(monkeypatch, tmp_path):
    rpc = AsyncMock()
    monkeypatch.setattr(TelegramClient, "__call__", rpc)
    monkeypatch.setattr(session, "profile_path", lambda: tmp_path)
    monkeypatch.setattr(session, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(session, "exclusive", nullcontext)
    monkeypatch.setattr(session, "load", lambda: {"session": "fake"})

    def connection(profile):
        client = ReadClient(None, 1, "fake")
        client._mb_entity_cache.set_self_user(1, False, 1)
        client.download_media = rpc.download_media
        return nullcontext(client)

    monkeypatch.setattr(session, "connection", connection)
    state = {"scope": digest("fake")}
    catalog = Catalog(state, None)
    for number in (22, 33):
        catalog.put(f"id:{number}", {"hash": 123, "names": []})
    monkeypatch.setattr(session, "read_protected", lambda path: json.loads(json.dumps(state)))
    monkeypatch.setattr(session, "write_protected", lambda path, value: state.update(value))
    rpc.snapshot = catalog
    return rpc


async def test_private_between_pages_does_not_advance_other_channel(api):
    def msg(number):
        return t.Message(number, t.PeerChannel(33), message="ok")

    api.side_effect = [
        t.messages.Messages([msg(9), msg(8)], [], [channel(33)], []),
        errors.ChannelPrivateError(None),
        t.messages.Messages([msg(8)], [], [channel(33)], []),
    ]
    for number in (22, 33):
        api.snapshot.put(f"topics:-10000000000{number}:all", [])
    first = await server.read_messages("-1000000000033", limit=1)
    assert first["next_before_id"] == 9
    with pytest.raises(ToolError, match="ChannelPrivateError"):
        await server.read_messages("-1000000000022")
    last = await server.read_messages("-1000000000033", before_id=first["next_before_id"])
    assert api.await_count == 3
    assert api.await_args.args[0].offset_id == 9
    assert api.snapshot.read("id:22") is None
    assert api.snapshot.read("topics:-1000000000022:all") is None
    assert api.snapshot.read("topics:-1000000000033:all") == []
    assert [m["id"] for m in first["messages"] + last["messages"]] == [9, 8]


@pytest.mark.parametrize("tool", ["topics", "search", "history"])
async def test_forbidden_target_is_not_an_empty_success(api, tool):
    if tool == "topics":
        api.return_value = t.messages.ForumTopics(0, [], [], [forbidden()], [], 0)
        action = server.find_topics
    else:
        api.return_value = t.messages.Messages([], [], [forbidden()], [])
        action = server.read_messages
    with pytest.raises(ToolError, match="inaccessible|unavailable"):
        await action("-1000000000022", query="find" if tool == "search" else "")
    assert api.await_count == 1
    assert api.snapshot.read("id:22") is None
    assert api.snapshot.read("topics:-1000000000022:all") is None


async def test_forbidden_direct_message_cannot_publish_media(api, tmp_path):
    photo = t.Photo(1, 2, b"ref", None, [t.PhotoCachedSize("x", 1, 1, b"data")], 3)
    msg = t.Message(7, t.PeerChannel(22), media=t.MessageMediaPhoto(photo=photo))
    api.return_value = t.messages.Messages([msg], [], [forbidden()], [])
    with pytest.raises(ToolError, match="inaccessible|unavailable"):
        await server.download_media("t.me/c/22/7")
    api.download_media.assert_not_awaited()
    assert not list(tmp_path.iterdir())


async def test_public_denial_removes_only_affected_cached_rows(api):
    chats = [{"id": -1000000000022, "title": "News"}, {"id": -1000000000033, "title": "News"}]
    api.snapshot.put("dialogs", ([{"chat": c, "names": []} for c in chats], 2, False))
    api.snapshot.put("public:other", {"chats": chats})
    api.return_value = t.contacts.Found([], [t.PeerChannel(22)], [forbidden()], [])
    result = await server.find_chats("news", public=True)
    assert result["chats"] == chats[1:]
    assert api.snapshot.read("public:other")["chats"] == chats[1:]
    local = await server.find_chats("news")
    assert not local["network_used"] and local["chats"] == chats[1:]
    assert api.await_count == 1


async def test_forbidden_related_entity_does_not_block_search(api):
    msg = t.Message(8, t.PeerChannel(33), message="ok")
    api.return_value = t.messages.Messages([msg], [], [forbidden(), channel(33)], [])
    result = await server.read_messages("-1000000000033", query="ok")
    assert [m["id"] for m in result["messages"]] == [8]
    assert api.snapshot.read("id:33") is not None


async def test_unavailable_username_does_not_resolve_or_read_messages(api):
    api.return_value = t.contacts.ResolvedPeer(t.PeerChannel(22), [forbidden()], [])
    with pytest.raises(ToolError, match="inaccessible"):
        await server.get_post("t.me/hidden/7")
    assert api.await_count == 1
    assert api.snapshot.read("id:22") is None and api.snapshot.read("id:33")


@pytest.mark.parametrize("incomplete", [True, False])
async def test_unavailable_linked_group_preserves_post_and_cache(api, incomplete):
    msg = t.Message(9, t.PeerChannel(33), message="ok", post=True)
    group = channel(22) if incomplete else forbidden()
    group.megagroup = True
    if incomplete:
        group.access_hash = None
    root = t.Message(44, t.PeerChannel(22))
    api.side_effect = [
        t.messages.Messages([msg], [], [channel(33)], []),
        t.messages.DiscussionMessage([root], 0, [group], []),
    ]
    result = await server.get_post("t.me/c/33/9", comments_limit=1)
    assert result["comments_unavailable"] and "comments" not in result
    assert api.await_count == 2 and api.snapshot.read("id:33") is not None
