"""Bounded reads. Keep channel post IDs and discussion message IDs separate."""

from dataclasses import dataclass, replace

from telethon import functions, utils
from telethon import types as t

from .content import describe, is_restricted
from .links import Link, parse_link


class ReadError(Exception):
    """Safe to expose to the caller."""


def belongs(message, peer):
    return isinstance(message, t.Message) and utils.get_peer_id(
        message.peer_id
    ) == utils.get_peer_id(peer)


def in_thread(message, root, *, general=False):
    header = message.reply_to
    if general and root == 1 and not getattr(header, "forum_topic", False):
        return True
    if (
        isinstance(header, t.MessageReplyHeader)
        and not header.reply_to_top_id
        and header.reply_to_peer_id
        and header.reply_to_peer_id != message.peer_id
    ):
        return False
    if isinstance(header, t.MessageReplyHeader):
        return (header.reply_to_top_id or header.reply_to_msg_id) == root


async def one(client, peer, number):
    msg = await client.get_messages(peer, ids=number)
    if not belongs(msg, peer) or msg.id != number:
        raise ReadError("Message unavailable in this chat.")
    return msg


async def discussion(client, peer, post):
    """The last returned message is the auto-forwarded thread root."""
    result = await client(functions.messages.GetDiscussionMessageRequest(peer, post.id))
    if result.messages:
        root = result.messages[-1]
        for group in result.chats:
            if (
                isinstance(group, t.Channel)
                and group.megagroup
                and root.peer_id == t.PeerChannel(group.id)
                and group.id != peer.channel_id
            ):
                if group.noforwards or getattr(root, "noforwards", False):
                    raise ReadError("Protected discussion.")
                return utils.get_input_peer(group), root.id
    raise ReadError("No linked discussion accessible for this post.")


@dataclass
class Target:
    peer: t.InputPeerChannel | t.InputPeerChat
    message: t.Message
    link: Link | None

    def url(self, number):
        if not self.link:
            return None
        if self.link.comment_id:
            return replace(self.link, comment_id=number).url
        return replace(self.link, message_id=number).url


async def locate(catalog, ref: str, message_id: int | None = None) -> Target:
    if message_id is None:
        link = parse_link(ref)
        peer = await catalog.resolve(link.peer)
        client = await catalog.api()
        msg = await one(client, peer, link.message_id)
        if (
            link.thread_id
            and msg.id != link.thread_id
            and not in_thread(msg, link.thread_id, general=bool(getattr(msg.chat, "forum", False)))
        ):
            raise ReadError("Message is outside the requested thread.")
        if link.comment_id:
            if is_restricted(msg):
                raise ReadError("Protected post.")
            peer, root = await discussion(client, peer, msg)
            msg = await one(client, peer, link.comment_id)
            if not in_thread(msg, root):
                raise ReadError("Comment is outside the requested discussion.")
    else:
        peer = await catalog.resolve(ref)
        client = await catalog.api()
        msg = await one(client, peer, message_id)
        link = permalink(peer, msg, catalog.username(peer))
    return Target(peer, msg, link)


def permalink(peer, msg, username=None):
    if isinstance(peer, t.InputPeerChannel):
        return Link(getattr(msg.chat, "username", None) or username or peer.channel_id, msg.id)
    return None


async def post_data(client, target: Target, album=True):
    msg = target.message
    members = [msg]
    if (
        album
        and msg.grouped_id
        and not is_restricted(msg)
        and not (target.link and target.link.single)
    ):
        ids = list(range(max(1, msg.id - 12), min(msg.id + 13, 2**31)))
        if isinstance(target.peer, t.InputPeerChat):
            nearby = await client.get_messages(
                target.peer, offset_id=msg.id, add_offset=-12, limit=25
            )
        else:
            nearby = await client.get_messages(target.peer, ids=ids)
        group = {
            m.id: m for m in nearby if belongs(m, target.peer) and m.grouped_id == msg.grouped_id
        }
        group[msg.id] = msg
        members = [group[i] for i in sorted(group)]
    return {
        "chat": str(utils.get_peer_id(target.peer)),
        "selected_id": msg.id,
        "messages": [dict(describe(m), url=target.url(m.id)) for m in members],
    }


async def _search(client, peer, query, root, offset, limit):
    # Telethon iter_messages(reply_to=..., search=...) silently ignores search.
    result = await client(
        functions.messages.SearchRequest(
            peer=peer,
            q=query,
            filter=t.InputMessagesFilterEmpty(),
            min_date=None,
            max_date=None,
            offset_id=offset,
            add_offset=0,
            limit=limit,
            max_id=0,
            min_id=0,
            hash=0,
            top_msg_id=root,
        )
    )
    entities = {utils.get_peer_id(e): e for e in [*result.chats, *result.users]}
    for m in result.messages:
        if belongs(m, peer):
            m._finish_init(client, entities, peer)
    return result.messages, getattr(result, "count", len(result.messages))


async def page(
    client, peer, *, query="", topic_id=None, before_id=0, limit=15, post=None, username=None
):
    if not 1 <= limit <= 50 or not 0 <= before_id < 2**31 or len(query) > 256:
        raise ValueError
    if query and not query.strip():
        raise ValueError
    root = topic_id
    origin = None
    if post:
        if is_restricted(post.message):
            raise ReadError("Protected post.")
        origin = post.link
        if origin and origin.comment_id:
            raise ReadError("Use the original post link to read the discussion.")
        if post.message.post:
            peer, root = await discussion(client, peer, post.message)
        else:
            root = post.message.id
    if root and not isinstance(peer, t.InputPeerChannel):
        raise ReadError("Threads require a channel or supergroup.")
    if query:
        rows, total = await _search(client, peer, query.strip(), root, before_id, limit + 1)
    else:
        rows = await client.get_messages(peer, reply_to=root, limit=limit + 1, offset_id=before_id)
        total = getattr(rows, "total", None)

    messages = []
    for m in rows[:limit]:
        if not belongs(m, peer):
            continue
        if root and not in_thread(
            m, root, general=topic_id == 1 and bool(getattr(m.chat, "forum", False))
        ):
            continue
        if origin and post.message.post:
            link = replace(origin, comment_id=m.id)
        else:
            link = permalink(peer, m, username)
        messages.append(dict(describe(m), url=link.url if link else None))
    more = len(rows) > limit or (
        bool(rows) and (total is None or total > len(rows)) and len(rows) <= limit
    )
    cursor = rows[min(len(rows), limit) - 1].id if more else None
    if cursor and before_id and cursor >= before_id:
        cursor = None
    return {
        "chat": str(utils.get_peer_id(peer)),
        "thread_id": root,
        "messages": messages,
        "total_hint": total,
        "next_before_id": cursor,
        "source_post": origin.url if origin else None,
    }
