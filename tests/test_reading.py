from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon import TelegramClient, functions
from telethon import types as t

from tg_mcp.links import Link
from tg_mcp.reading import ReadError, Target, in_thread, locate, one, page, post_data

PEER = t.InputPeerChannel(55, 66)


def msg(number, peer=55, root=None, **kwargs):
    reply = t.MessageReplyHeader(reply_to_msg_id=root) if root else None
    return t.Message(number, t.PeerChannel(peer), None, "sample", reply_to=reply, **kwargs)


def catalog(client):
    return SimpleNamespace(api=AsyncMock(return_value=client), resolve=AsyncMock(return_value=PEER))


@pytest.mark.parametrize("noforwards", [False, True])
async def test_album_filters_other_peers_and_group_ids(noforwards):
    c = AsyncMock()
    selected = msg(6, grouped_id=90, noforwards=noforwards)
    target = Target(PEER, selected, Link("example", 6))
    c.get_messages.return_value = [
        msg(3, peer=2, grouped_id=90),
        None,
        msg(4, grouped_id=91),
        msg(5, grouped_id=90),
    ]
    result = await post_data(c, target)
    assert [m["id"] for m in result["messages"]] == [5, 6]
    assert result["messages"][1]["text"] == "sample"
    target.link = Link("example", 6, single=True)
    assert len((await post_data(c, target))["messages"]) == 1
    assert c.get_messages.await_count == 1


async def test_reject_wrong_peer_or_message():
    c = AsyncMock()
    c.get_messages.side_effect = [msg(2, peer=4), msg(3), None]
    for _ in range(3):
        with pytest.raises(ReadError):
            await one(c, PEER, 2)


def test_thread_scope_and_general():
    assert not in_thread(msg(2), 1)
    assert in_thread(msg(2), 1, general=True)
    m = msg(2, root=8)
    m.reply_to.reply_to_peer_id = t.PeerChannel(444)
    assert not in_thread(m, 8)


@pytest.mark.parametrize("noforwards", [False, True])
async def test_read_comment_checks_discussion_root_and_pagination(noforwards):
    c = AsyncMock()
    post = msg(42, post=True, noforwards=noforwards)
    group = t.Channel(
        7, "Group", t.ChatPhotoEmpty(), None, access_hash=99, megagroup=True, noforwards=noforwards
    )
    root = msg(11, peer=7, noforwards=noforwards)
    c.return_value = SimpleNamespace(messages=[root], chats=[group])
    comment = msg(18, peer=7, root=11, noforwards=noforwards)
    other = msg(17, peer=7, root=13)
    c.get_messages.side_effect = [
        post,
        comment,
        post,
        other,
        [comment, other, msg(16, peer=7, root=11)],
    ]
    ref = "https://t.me/example/42?comment=18"
    assert (await locate(catalog(c), ref)).message is comment
    with pytest.raises(ReadError):
        await locate(catalog(c), ref[:-2] + "17")
    result = await page(c, PEER, post=Target(PEER, post, Link("example", 42)), limit=2)
    assert result["thread_id"] == 11 and result["next_before_id"] == 17
    assert [r["url"] for r in result["messages"]] == [ref]
    assert result["messages"][0]["text"] == "sample"
    assert c.get_messages.await_args.kwargs["reply_to"] == 11


async def test_history_reads_noforwards_and_keeps_ttl_filter():
    c = AsyncMock()
    c.get_messages.return_value = [msg(8, noforwards=True), msg(7, ttl_period=10)]
    rows = (await page(c, PEER))["messages"]
    assert rows[0]["text"] == "sample"
    assert rows[1]["restricted"] and "text" not in rows[1]


async def test_forum_search_uses_top_id_and_text():
    client = TelegramClient(None, 1, "test")

    class Fake:
        _self_id = None
        _mb_entity_cache = client._mb_entity_cache

        async def __call__(self, request):
            assert isinstance(request, functions.messages.SearchRequest)
            assert request.q == "asyncio" and request.top_msg_id == 94 and request.offset_id == 101
            bytes(request)
            return SimpleNamespace(
                messages=[msg(100, root=94, noforwards=True), msg(99, root=93)], users=[], chats=[]
            )

    result = await page(Fake(), PEER, query="asyncio", topic_id=94, before_id=101)
    assert [m["id"] for m in result["messages"]] == [100]
    assert result["messages"][0]["text"] == "sample"
    assert result["next_before_id"] is None
