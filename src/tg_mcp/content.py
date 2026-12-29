"""Describe already-fetched messages without serializing Telethon's private fields."""

import re
from urllib.parse import urlsplit

from telethon import utils
from telethon.tl import types as t

_VISIBLE = re.compile(r"""(?i)\b(?:https?://|www\.|t\.me/|telegram\.me/|tg://)[^\s<>"'«»]+""")


def _links(message: t.Message, text: str) -> list[dict]:
    links = []

    def add(source: str, label: str, url: str) -> None:
        if not url or any(char.isspace() or ord(char) < 32 for char in url):
            return
        if not re.match(r"(?i)^[a-z][a-z0-9+.-]*:", url):
            url = "https://" + url
        try:
            parts = urlsplit(url)
            if not parts.hostname or parts.username is not None:
                return
        except ValueError:
            return
        if parts.scheme in ("http", "https") or (
            parts.scheme == "tg" and parts.netloc in ("resolve", "privatepost")
        ):
            links.append({"source": source, "text": label, "url": url})

    # Entity offsets are UTF-16 code units. Mask labels so links disguised as
    # other URLs do not also produce misleading plain-text destinations.
    encoded = text.encode("utf-16-le")
    plain = bytearray(encoded)
    for entity in message.entities or ():
        if not isinstance(entity, (t.MessageEntityUrl, t.MessageEntityTextUrl)):
            continue
        start = 2 * entity.offset
        end = start + 2 * entity.length
        if not 0 <= start < end <= len(encoded):
            continue
        label = encoded[start:end].decode("utf-16-le", errors="replace")
        plain[start:end] = b" \x00" * entity.length
        if isinstance(entity, t.MessageEntityTextUrl):
            add("text_url", label, entity.url)
        else:
            add("url", label, label)

    for match in _VISIBLE.finditer(plain.decode("utf-16-le", errors="replace")):
        url = match.group().rstrip(".,;:!?…")
        for left, right in ("()", "[]", "{}"):
            if url.endswith(right) and url.count(right) > url.count(left):
                url = url[:-1]
        add("text", url, url)

    for row in getattr(message.reply_markup, "rows", ()):
        for button in row.buttons:
            # Telethon 1.46 moved URLs to button.type. Never emit callback
            # payloads or login/web-app buttons.
            action = getattr(button, "type", button)
            if type(action).__name__ in ("KeyboardButtonUrl", "InlineButtonTypeUrl"):
                add("button", button.text, action.url)
    page = message.web_preview
    if page:
        add("preview", page.title or page.display_url, page.url)
    return links


def _media(message: t.Message) -> dict | None:
    media = message.media
    if media is None or isinstance(media, t.MessageMediaEmpty):
        return None
    if isinstance(media, t.MessageMediaWebPage):
        page = message.web_preview
        if page:
            return {
                "type": "webpage",
                "site": page.site_name,
                "title": page.title,
                "description": page.description,
                "author": page.author,
            }
    if isinstance(media, t.MessageMediaPoll):
        poll, results = media.poll, media.results
        votes = {r.option: r.voters for r in results.results or ()}
        return {
            "type": "poll",
            "question": poll.question.text,
            "answers": [
                {"text": answer.text.text, "voters": votes.get(answer.option)}
                for answer in poll.answers
            ],
            "total_voters": results.total_voters,
            "multiple_choice": bool(poll.multiple_choice),
            "quiz": bool(poll.quiz),
            "closed": bool(poll.closed),
        }
    if isinstance(media, (t.MessageMediaPhoto, t.MessageMediaDocument)) and message.file:
        file = message.file
        kinds = ("photo", "sticker", "voice", "video_note", "gif", "video", "audio")
        kind = next((name for name in kinds if getattr(message, name)), "document")
        dimensions = kind != "photo" or bool(message.photo.sizes)
        return {
            "type": kind,
            "mime_type": file.mime_type,
            "name": file.name,
            "size": file.size,
            "width": file.width if dimensions else None,
            "height": file.height if dimensions else None,
            "duration": file.duration,
            "title": file.title,
            "performer": file.performer,
            "spoiler": bool(media.spoiler),
        }
    return {"type": type(media).__name__.removeprefix("MessageMedia").lower()}


def _reactions(message: t.Message) -> list[dict]:
    counts = []
    for item in getattr(message.reactions, "results", ()):
        reaction = item.reaction
        if isinstance(reaction, t.ReactionEmoji):
            counts.append({"emoji": reaction.emoticon, "count": item.count})
        elif isinstance(reaction, t.ReactionCustomEmoji):
            counts.append({"custom_emoji_id": str(reaction.document_id), "count": item.count})
        elif isinstance(reaction, t.ReactionPaid):
            counts.append({"paid": True, "count": item.count})
    return counts


def is_restricted(message: t.Message) -> bool:
    """Apply the same content policy to metadata and attachments."""
    return bool(
        message.noforwards
        or getattr(message.chat, "noforwards", False)
        or message.ttl_period
        or getattr(message.media, "ttl_seconds", None)
    )


def describe(message: t.Message) -> dict:
    """Return untrusted message data. Never follow links or resolve users."""
    if is_restricted(message):
        return {"id": message.id, "restricted": True}

    text = message.raw_text or ""
    sender = message.sender
    reply = message.reply_to
    forward = message.fwd_from
    return {
        "id": message.id,
        "date": message.date.isoformat() if message.date else None,
        "edit_date": message.edit_date.isoformat() if message.edit_date else None,
        "grouped_id": str(message.grouped_id) if message.grouped_id is not None else None,
        "text": text,
        "author": {
            "id": message.sender_id,
            "name": utils.get_display_name(sender) if sender else None,
            "username": getattr(sender, "username", None),
            "signature": message.post_author,
        },
        "links": _links(message, text),
        "media": _media(message),
        "reply": {
            "message_id": reply.reply_to_msg_id,
            "top_id": reply.reply_to_top_id,
            "peer_id": utils.get_peer_id(reply.reply_to_peer_id)
            if reply.reply_to_peer_id
            else None,
            "quote": reply.quote_text,
        }
        if isinstance(reply, t.MessageReplyHeader)
        else None,
        "forward": {
            "peer_id": utils.get_peer_id(forward.from_id) if forward.from_id else None,
            "name": forward.from_name,
            "signature": forward.post_author,
            "channel_post": forward.channel_post,
            "date": forward.date.isoformat() if forward.date else None,
        }
        if forward
        else None,
        "views": message.views,
        "forwards": message.forwards,
        "replies": message.replies.replies if message.replies else None,
        "reactions": _reactions(message),
    }
