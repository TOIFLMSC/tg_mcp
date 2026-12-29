import json
from datetime import UTC, datetime
from inspect import signature

import pytest
from telethon.tl import types as t

from tg_mcp.content import describe

DATE = datetime(2026, 1, 2, tzinfo=UTC)


def message(text="caption", **kwargs):
    return t.Message(123, t.PeerChannel(50), date=DATE, message=text, **kwargs)


def photo():
    return t.Photo(1, 987654321, b"private reference", DATE, [t.PhotoSize("x", 20, 10, 500)], 2)


@pytest.mark.parametrize(
    "args",
    [
        {"noforwards": True, "ttl_period": 1},
        {"ttl_period": 1},
        {"media": t.MessageMediaPhoto(photo=photo(), ttl_seconds=5)},
        {"media": t.MessageMediaDocument(ttl_seconds=1)},
    ],
)
def test_restricted(args):
    assert describe(message("never return this", **args)) == {"id": 123, "restricted": True}


@pytest.mark.parametrize("flag_on_chat", [False, True])
def test_noforwards_keeps_text_links_and_attachment_metadata(flag_on_chat):
    post = message(
        "See https://example.test",
        noforwards=not flag_on_chat,
        media=t.MessageMediaPhoto(photo=photo()),
    )
    post._chat = t.Channel(50, "Test", t.ChatPhotoEmpty(), DATE, noforwards=flag_on_chat)
    result = describe(post)
    assert result["text"] == post.raw_text
    assert result["links"][0]["url"] == "https://example.test"
    assert result["media"]["type"] == "photo"


def test_urls_utf16_hidden_labels_and_plain_text():
    text = "🚀 t.me/abcde/4 https://fake.test (https://wiki.test/a_(b))."
    result = describe(
        message(
            text,
            entities=[
                t.MessageEntityUrl(3, 12),
                t.MessageEntityTextUrl(16, 17, "https://actual.test"),
            ],
        )
    )
    assert result["text"] == text
    assert result["links"] == [
        {"source": "url", "text": "t.me/abcde/4", "url": "https://t.me/abcde/4"},
        {"source": "text_url", "text": "https://fake.test", "url": "https://actual.test"},
        {"source": "text", "text": "https://wiki.test/a_(b)", "url": "https://wiki.test/a_(b)"},
    ]


def test_buttons_and_preview_are_metadata_only():
    if hasattr(t, "KeyboardInlineButton"):
        row = t.KeyboardInlineButtonRow(
            [
                t.KeyboardInlineButton("read", t.InlineButtonTypeUrl("https://read.test")),
                t.KeyboardInlineButton(
                    "login", t.InlineButtonTypeUrlAuth("https://secret.test", 1)
                ),
                t.KeyboardInlineButton("click", t.InlineButtonTypeCallback(b"private")),
            ]
        )
    else:
        row = t.KeyboardButtonRow(
            [
                t.KeyboardButtonUrl("read", "https://read.test"),
                t.KeyboardButtonUrlAuth("login", "https://secret.test", 1),
                t.KeyboardButtonCallback("click", b"private"),
            ]
        )
    page = t.WebPage(1, "https://site.test", "site.test", 0, title="site", photo=photo())
    result = describe(
        message(media=t.MessageMediaWebPage(page), reply_markup=t.ReplyInlineMarkup([row]))
    )
    assert result["links"] == [
        {"source": "button", "text": "read", "url": "https://read.test"},
        {"source": "preview", "text": "site", "url": "https://site.test"},
    ]
    assert result["media"]["type"] == "webpage"
    assert "private" not in json.dumps(result)


def test_hidden_links_ignore_opaque_actions_and_credentials():
    result = describe(
        message(
            "A B C D",
            entities=[
                t.MessageEntityTextUrl(0, 1, "tg://login?token=secret"),
                t.MessageEntityTextUrl(2, 1, "file:///private"),
                t.MessageEntityTextUrl(4, 1, "https://user:pass@example.test"),
                t.MessageEntityTextUrl(6, 1, "javascript:alert(1)"),
            ],
        )
    )
    assert result["links"] == []


def test_photo_context_and_private_fields():
    post = message(
        media=t.MessageMediaPhoto(photo=photo(), spoiler=True),
        from_id=t.PeerUser(101),
        reply_to=t.MessageReplyHeader(reply_to_msg_id=50, reply_to_top_id=9, quote_text="hi"),
        fwd_from=t.MessageFwdHeader(DATE, from_id=t.PeerChannel(42), channel_post=55),
        views=7,
        forwards=0,
        replies=t.MessageReplies(8, 1),
        grouped_id=2**60 + 1,
        reactions=t.MessageReactions(
            [
                t.ReactionCount(t.ReactionEmoji("⭐"), 7),
                t.ReactionCount(t.ReactionCustomEmoji(2**61), 2),
                t.ReactionCount(t.ReactionPaid(), 12),
            ]
        ),
    )
    post._sender = t.User(101, first_name="Test", phone="private-phone", access_hash=987654321)
    result = describe(post)
    encoded = json.dumps(result)
    assert "private" not in encoded and "987654321" not in encoded
    assert result["media"]["type"] == "photo"
    assert result["media"]["mime_type"] == "image/jpeg"
    assert result["media"]["size"] == 500
    assert result["media"]["spoiler"]
    assert result["author"]["name"] == "Test"
    assert result["author"]["id"] == 101
    assert result["reply"]["message_id"] == 50
    assert result["forward"]["channel_post"] == 55
    assert result["date"] == DATE.isoformat()
    assert result["grouped_id"] == str(2**60 + 1)
    assert (result["views"], result["forwards"], result["replies"]) == (7, 0, 8)
    assert result["reactions"] == [
        {"emoji": "⭐", "count": 7},
        {"custom_emoji_id": str(2**61), "count": 2},
        {"paid": True, "count": 12},
    ]


def test_document_attributes():
    video = t.Document(
        2,
        987654321,
        b"private",
        DATE,
        "video/mp4",
        100,
        3,
        [t.DocumentAttributeVideo(6.5, 30, 15), t.DocumentAttributeFilename("film.mp4")],
    )
    result = describe(message(media=t.MessageMediaDocument(document=video)))
    assert "987654321" not in json.dumps(result)
    media = result["media"]
    assert (media["type"], media["name"], media["mime_type"]) == ("video", "film.mp4", "video/mp4")
    assert (media["duration"], media["width"], media["height"], media["size"]) == (6.5, 30, 15, 100)


def test_contact_payload_is_never_included():
    contact = t.MessageMediaContact("private phone", "Test", "Contact", "private vcard", 1)
    result = describe(message(media=contact))
    assert result["media"] == {"type": "contact"}
    assert "private" not in json.dumps(result)


def test_poll_aggregates_only():
    answers = [t.PollAnswer(t.TextWithEntities(text, []), text.encode()) for text in ("A", "B")]
    params = {"hash": 1} if "hash" in signature(t.Poll).parameters else {}
    poll = t.Poll(1, t.TextWithEntities("Which?", []), answers, **params)
    results = t.PollResults(
        results=[t.PollAnswerVoters(b"B", voters=4, chosen=True)],
        total_voters=4,
        recent_voters=[t.PeerUser(987654321)],
    )
    result = describe(message(media=t.MessageMediaPoll(poll, results)))
    assert "987654321" not in json.dumps(result)
    assert result["media"]["question"] == "Which?"
    assert result["media"]["answers"] == [{"text": "A", "voters": None}, {"text": "B", "voters": 4}]
