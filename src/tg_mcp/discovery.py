"""Bounded discovery of Telegram groups, channels and forum topics."""

import re
from datetime import UTC, datetime

from telethon import functions, utils
from telethon.tl import types as t

from .links import _MAX_CHANNEL_ID, Link, _username

_DIALOG_LIMIT = 500
_NOT_FOUND = "Group or channel not found"
_INVALID = "Invalid group or channel reference"
_WEB = re.compile(r"(?i:(?:https?://)?(?:t\.me|telegram\.me))/([a-zA-Z0-9_]+)/?")


def _validate(query: str, limit: int) -> str:
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Limit must be between 1 and 100")
    if not isinstance(query, str) or len(query) > 256 or not query.isprintable():
        raise ValueError("Invalid query")
    return query.strip()


def _reference(ref: str | int) -> str | t.PeerChat | t.PeerChannel:
    if isinstance(ref, str) and ref.isascii() and len(ref) <= 128:
        if re.fullmatch(r"-[1-9][0-9]{0,12}", ref):
            ref, kind = utils.resolve_id(int(ref))
            if kind is t.PeerChat:
                if ref < 10**12:
                    return t.PeerChat(ref)
                raise ValueError(_INVALID)
        else:
            match = _WEB.fullmatch(ref)
            try:
                name = _username(match[1] if match else ref.removeprefix("@"))
            except ValueError:
                raise ValueError(_INVALID) from None
            if name not in ("me", "self"):
                return name
    if type(ref) is int and 1 <= ref <= _MAX_CHANNEL_ID:
        return t.PeerChannel(ref)
    raise ValueError(_INVALID)


def _supported(chat) -> bool:
    if isinstance(chat, t.Chat):
        return not (chat.left or chat.deactivated or chat.migrated_to)
    return (
        isinstance(chat, t.Channel)
        and 1 <= chat.id <= _MAX_CHANNEL_ID
        and not chat.monoforum
        and not chat.min
        and chat.access_hash is not None
    )


async def resolve_peer(client, ref: str | int) -> t.InputPeerChannel | t.InputPeerChat:
    """Never pass arbitrary strings to Telethon's phone/invite/name resolver."""
    target = _reference(ref)
    if isinstance(target, str):
        result = await client(functions.contacts.ResolveUsernameRequest(username=target))
        if isinstance(result.peer, t.PeerChannel):
            for chat in result.chats:
                if (
                    isinstance(chat, t.Channel)
                    and chat.id == result.peer.channel_id
                    and _supported(chat)
                ):
                    return utils.get_input_peer(chat)
        raise LookupError(_NOT_FOUND)

    if isinstance(target, t.PeerChannel) and hasattr(client, "session"):
        # Ask only the current session cache; a fresh StringSession has no entities.
        try:
            cached = client.session.get_input_entity(target)
        except ValueError:
            pass
        else:
            if isinstance(cached, t.InputPeerChannel) and cached.channel_id == target.channel_id:
                return cached

    marked_id = utils.get_peer_id(target)
    records, _, _ = await dialogs(client)
    for record in records:
        if record["chat"]["id"] == marked_id:
            if isinstance(target, t.PeerChat):
                return t.InputPeerChat(target.chat_id)
            return t.InputPeerChannel(target.channel_id, record["hash"])
    raise LookupError(_NOT_FOUND)


def _names(chat) -> list[str]:
    names = [alias.username for alias in getattr(chat, "usernames", None) or () if alias.active]
    if getattr(chat, "username", None):
        names.insert(0, chat.username)
    return names


def _describe(chat, source: str) -> dict:
    marked_id = utils.get_peer_id(chat)
    username = next(iter(_names(chat)), None)
    kind = "group" if isinstance(chat, t.Chat) else "supergroup" if chat.megagroup else "channel"
    return {
        "ref": f"@{username}" if username else str(marked_id),
        "id": marked_id,
        "title": chat.title,
        "username": username,
        "kind": kind,
        "forum": bool(getattr(chat, "forum", False)),
        "source": source,
    }


async def dialogs(client):
    if hasattr(client, "directory"):
        return await client.directory()
    records = []
    scanned = 0
    async for dialog in client.iter_dialogs(limit=_DIALOG_LIMIT + 1):
        if scanned == _DIALOG_LIMIT:
            return records, scanned, True
        scanned += 1
        chat = dialog.entity
        if _supported(chat):
            records.append(
                {
                    "chat": _describe(chat, "dialog"),
                    "names": _names(chat),
                    "hash": getattr(chat, "access_hash", None),
                }
            )
    return records, scanned, False


async def find_chats(client, query: str, limit: int = 10, public: bool = False) -> dict:
    """Match locally in recent dialogs. Only explicit public search sends q to Telegram."""
    query = _validate(query, limit).removeprefix("@").strip()
    if not query or type(public) is not bool:
        raise ValueError("Invalid chat search")
    needle = query.casefold()
    hits = {}
    records, scanned, truncated = await dialogs(client)
    for record in records:
        chat = record["chat"]
        if any(needle in v.casefold() for v in [chat["title"], *record["names"]]):
            hits[chat["id"]] = chat
            if len(hits) > limit:
                truncated = True
                break

    if public:
        result = await client(functions.contacts.SearchRequest(q=query, limit=100))
        for chat in result.chats:
            if isinstance(chat, t.ChannelForbidden):
                hits.pop(utils.get_peer_id(chat), None)
        channels = {c.id: c for c in result.chats if isinstance(c, t.Channel) and _supported(c)}
        for peer in result.results:
            if isinstance(peer, t.PeerChannel):
                chat = channels.get(peer.channel_id)
                if chat and _names(chat):
                    hits.setdefault(utils.get_peer_id(chat), _describe(chat, "public"))
        truncated |= len(result.results) >= 100 or len(hits) > limit
    return {
        "chats": list(hits.values())[:limit],
        "truncated": truncated,
        "dialogs_scanned": scanned,
        "public_search": public,
    }


async def find_topics(
    client,
    peer: t.InputPeerChannel,
    query: str = "",
    limit: int = 30,
    offset_id: int = 0,
    *,
    offset_topic: int = 0,
    offset_date: int = 0,
) -> dict:
    """Pass the complete next_offset object to continue, keeping the same peer and query."""
    query = _validate(query, limit)
    if not isinstance(peer, t.InputPeerChannel) or not 1 <= peer.channel_id <= _MAX_CHANNEL_ID:
        raise ValueError("A forum supergroup is required")
    offsets = (offset_id, offset_topic, offset_date)
    if any(type(v) is not int or not 0 <= v < 2**31 for v in offsets) or (
        any(offsets) and not all(offsets)
    ):
        raise ValueError("Invalid topic offset")
    result = await client(
        functions.messages.GetForumTopicsRequest(
            peer=peer,
            q=query or None,
            limit=limit,
            offset_id=offset_id,
            offset_topic=offset_topic,
            offset_date=datetime.fromtimestamp(offset_date, UTC) if offset_date else None,
        )
    )
    channel = t.PeerChannel(peer.channel_id)
    topics = [
        topic
        for topic in result.topics[:limit]
        if isinstance(topic, t.ForumTopic) and topic.peer == channel
    ]
    # Telegram may return a short page even when there are more results.
    truncated = bool(result.topics) and (bool(offset_id) or result.count > len(topics))
    cursor = None
    if truncated and topics:
        last = topics[-1]
        date = last.date
        if not result.order_by_create_date:
            date = next(
                (
                    m.date
                    for m in result.messages
                    if m.id == last.top_message and m.peer_id == channel
                ),
                None,
            )
        if date and last.top_message and last.id != offset_topic:
            cursor = {
                "offset_id": last.top_message,
                "offset_topic": last.id,
                "offset_date": int(date.timestamp()),
            }
    return {
        "topics": [
            {
                "id": topic.id,
                "title": topic.title,
                "top_message": topic.top_message,
                "closed": bool(topic.closed),
                "pinned": bool(topic.pinned),
                "url": Link(peer.channel_id, topic.id).url,
            }
            for topic in topics
        ],
        "total": result.count,
        "next_offset": cursor,
        "truncated": truncated,
    }
