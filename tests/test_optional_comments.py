import asyncio
from contextlib import nullcontext
from unittest.mock import AsyncMock

import pytest
from mcp.server.fastmcp.exceptions import ToolError
from telethon import errors
from telethon import types as t

from tg_mcp import catalog, server, session


@pytest.fixture
def discussion(tmp_path, monkeypatch):
    client = AsyncMock()
    client.denied = set()
    client._self_id = 1
    client.get_messages.return_value = t.Message(42, t.PeerChannel(33), None, "sample", post=True)
    monkeypatch.setattr(session, "profile_path", lambda: tmp_path)
    monkeypatch.setattr(session, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(session, "exclusive", nullcontext)
    monkeypatch.setattr(session, "load", lambda: {"session": "fake"})
    monkeypatch.setattr(session, "connection", lambda profile: nullcontext(client))
    state = {"scope": catalog.digest("fake")}
    catalog.Catalog(state, None).put("id:33", {"hash": 123, "names": []})
    monkeypatch.setattr(session, "read_protected", lambda path: state)
    monkeypatch.setattr(session, "write_protected", lambda path, value: state.update(value))
    return client


async def test_private_discussion_preserves_post(discussion):
    discussion.side_effect = errors.ChannelPrivateError(None)
    post = await server.get_post("t.me/c/33/42", comments_limit=2)
    assert post["messages"][0]["text"] == "sample"
    assert post["comments_unavailable"] and "comments" not in post
    discussion.assert_awaited_once()


@pytest.mark.parametrize(
    "failure, expected, match",
    [
        (errors.UnauthorizedError(None, "secret"), ToolError, "Login required"),
        (errors.AuthKeyError(None, "secret"), ToolError, "Login required"),
        (errors.FloodWaitError(None, capture=42), ToolError, "Wait 42 seconds"),
        (errors.FloodPremiumWaitError(None, capture=42), ToolError, "Wait 42 seconds"),
        (asyncio.CancelledError(), asyncio.CancelledError, None),
    ],
)
async def test_optional_comments_propagate_global_failures(discussion, failure, expected, match):
    discussion.side_effect = failure
    with pytest.raises(expected, match=match) as caught:
        await server.get_post("t.me/c/33/42", comments_limit=2)
    assert "secret" not in str(caught.value)
    discussion.assert_awaited_once()
