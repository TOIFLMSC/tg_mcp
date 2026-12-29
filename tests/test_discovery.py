from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon import errors, functions
from telethon.sessions import StringSession
from telethon.tl import types as t

from tg_mcp.discovery import find_chats, find_topics, resolve_peer


def channel(id=33, **kwargs):
    return t.Channel(id, "Группа", t.ChatPhotoEmpty(), None, access_hash=8822, **kwargs)


def group():
    return t.Chat(33, "Группа", t.ChatPhotoEmpty(), 4, None, 1)


class Fake:
    def __init__(self, *entries):
        self.session = StringSession()
        self.entries = entries
        self.requests = AsyncMock()
        self.limits = []

    async def iter_dialogs(self, limit):
        self.limits.append(limit)
        for entry in self.entries[:limit]:
            yield SimpleNamespace(entity=entry)

    async def __call__(self, request):
        bytes(request)  # Check compatibility with the installed Telethon schema.
        return await self.requests(request)


async def test_local_only_and_reusable_refs_even_with_overlapping_ids():
    client = Fake(
        t.User(33, first_name="Группа"),
        t.ChatForbidden(33, "Группа"),
        channel(monoforum=True),
        channel(megagroup=True, forum=True),
        group(),
    )
    result = await find_chats(client, "ГРУПП")
    assert not result["truncated"] and not result["public_search"]
    assert "8822" not in str(result)
    first, second = result["chats"]
    assert first["forum"] and first["kind"] == "supergroup"
    assert first["ref"] == "-1000000000033"
    assert second["kind"] == "group" and second["ref"] == "-33"
    assert await resolve_peer(client, first["ref"]) == t.InputPeerChannel(33, 8822)
    assert await resolve_peer(client, second["ref"]) == t.InputPeerChat(33)
    client.requests.assert_not_awaited()


async def test_public_search_only_uses_ranked_channel_results_and_deduplicates():
    alias = t.Username("MyNews", active=True)
    mine = channel(username="Updates", usernames=[alias])
    client = Fake(mine)
    client.requests.return_value = t.contacts.Found(
        [],
        [t.PeerUser(5), t.PeerChannel(33), t.PeerChannel(6), t.PeerChannel(7)],
        [mine, channel(5, username="Extra"), channel(6, username="OtherNews"), channel(7)],
        [t.User(5, first_name="Private")],
    )
    result = await find_chats(client, "@news", public=True)
    client.requests.assert_awaited_once_with(functions.contacts.SearchRequest("news", 100))
    assert [(c["ref"], c["source"]) for c in result["chats"]] == [
        ("@Updates", "dialog"),
        ("@OtherNews", "public"),
    ]


async def test_dialog_scan_and_output_are_bounded():
    client = Fake(*([t.User(1)] * 500), channel())
    result = await find_chats(client, "Группа")
    assert not result["chats"] and result["truncated"] and result["dialogs_scanned"] == 500
    with pytest.raises(LookupError):
        await resolve_peer(client, 33)
    assert client.limits == [501, 501]
    result = await find_chats(Fake(group(), channel()), "Группа", limit=1)
    assert len(result["chats"]) == 1 and result["truncated"]


async def test_typed_session_cache():
    client = Fake()
    client.session.process_entities([channel()])
    assert await resolve_peer(client, 33) == t.InputPeerChannel(33, 8822)
    assert not client.limits


@pytest.mark.parametrize("ref", ["@News", "news", "https://t.me/News/", "t.me/News"])
async def test_username_resolution(ref):
    client = Fake()
    client.requests.return_value = t.contacts.ResolvedPeer(t.PeerChannel(33), [channel()], [])
    assert await resolve_peer(client, ref) == t.InputPeerChannel(33, 8822)
    client.requests.assert_awaited_once_with(functions.contacts.ResolveUsernameRequest("news"))


@pytest.mark.parametrize("peer", [t.PeerUser(33), t.PeerChannel(42), t.PeerChat(33)])
async def test_never_resolve_a_user_or_unrelated_channel(peer):
    client = Fake()
    client.requests.return_value = t.contacts.ResolvedPeer(peer, [channel()], [])
    with pytest.raises(LookupError):
        await resolve_peer(client, "@news")


async def test_rpc_errors_propagate():
    client = Fake()
    client.requests.side_effect = errors.FloodWaitError(request=None, capture=22)
    with pytest.raises(errors.FloodWaitError):
        await resolve_peer(client, "news")


@pytest.mark.parametrize(
    "ref",
    [
        None,
        True,
        0,
        -44,
        997852516353,
        "-1000000000000",
        "-2000000000000",
        "-01",
        "me",
        "@self",
        "@@",
        "joinchat",
        "+4411111",
        "123456",
        "t.me/+Data",
        "t.me/joinchat/hash",
        "tg://resolve?domain=news",
        "https://t.me@other.com/news",
        "t.me/news?start=bot",
        "t.me/news/2",
        "t.me/KelvinK",
    ],
)
async def test_reject_bad_references_before_network(ref):
    with pytest.raises(ValueError, match="^Invalid group or channel reference$"):
        await resolve_peer(None, ref)


@pytest.mark.parametrize("query", ["", "  ", "@", "\x00", "X" * 257])
async def test_require_explicit_search(query):
    with pytest.raises(ValueError):
        await find_chats(None, query)


@pytest.mark.parametrize("limit", [True, 0, -1, 101])
async def test_require_bounded_limit(limit):
    with pytest.raises(ValueError):
        await find_chats(None, "query", limit)
    with pytest.raises(ValueError):
        await find_topics(None, t.InputPeerChannel(33, 99), limit=limit)


@pytest.mark.parametrize("by_creation", [True, False])
async def test_topics_correct_sort_date_and_next_page(by_creation):
    client = Fake()
    peer = t.InputPeerChannel(33, 8822)
    anchor = t.PeerChannel(33)
    creation = datetime(2025, 1, 1, tzinfo=UTC)
    activity = datetime(2026, 1, 1, tzinfo=UTC)
    topic = t.ForumTopic(7, creation, anchor, "News", 0, 9, 0, 0, 0, 0, 0, 0, anchor, None)
    messages = [t.Message(9, t.PeerUser(1), creation), t.Message(9, anchor, activity)]
    client.requests.side_effect = [
        t.messages.ForumTopics(
            50, [t.ForumTopicDeleted(2), topic], messages, [], [], 0, by_creation
        ),
        t.messages.ForumTopics(50, [], [], [], [], 0),
    ]
    page = await find_topics(client, peer, "News")
    assert page["topics"] == [
        {
            "id": 7,
            "title": "News",
            "top_message": 9,
            "closed": False,
            "pinned": False,
            "url": "https://t.me/c/33/7",
        }
    ]
    assert page["truncated"]
    second = await find_topics(client, peer, "News", **page["next_offset"])
    assert second["next_offset"] is None and not second["truncated"]
    client.requests.assert_awaited_with(
        functions.messages.GetForumTopicsRequest(
            peer, creation if by_creation else activity, 9, 7, 30, q="News"
        )
    )


async def test_topics_reject_wrong_peer_and_partial_offset():
    with pytest.raises(ValueError):
        await find_topics(None, t.InputPeerUser(1, 1))
    with pytest.raises(ValueError):
        await find_topics(None, t.InputPeerChannel(1, 1), offset_id=12)


async def test_topic_cursor_never_uses_another_peers_message_date():
    client = Fake()
    date = datetime(2026, 1, 1, tzinfo=UTC)
    peer = t.PeerChannel(33)
    other = t.PeerUser(33)
    topic = t.ForumTopic(7, date, peer, "News", 0, 9, 0, 0, 0, 0, 0, 0, peer, None)
    private = t.ForumTopic(8, date, other, "Private", 0, 9, 0, 0, 0, 0, 0, 0, other, None)
    client.requests.return_value = t.messages.ForumTopics(
        40, [topic, private], [t.Message(9, other, date)], [], [], 0
    )
    result = await find_topics(client, t.InputPeerChannel(33, 8822))
    assert result["truncated"] and result["next_offset"] is None
    assert [row["title"] for row in result["topics"]] == ["News"]
