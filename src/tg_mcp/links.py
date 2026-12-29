"""Parse Telegram message links without resolving peers or opening URLs."""

import re
from dataclasses import dataclass

# https://core.telegram.org/api/links#message-links
_WEB = re.compile(
    r"(?i:(?:https?://)?(?:t\.me|telegram\.me))/"
    r"(?:c/(?P<channel>[0-9]+)|(?:s/)?(?P<username>[a-zA-Z0-9_]+))/"
    r"(?:(?P<thread>[0-9]+)/)?(?P<post>[0-9]+)/?"
)
_RESERVED = frozenset(
    "addemoji addlist addstickers addstyle addtheme auction auth boost call confirmphone "
    "contact giftcode invoice joinchat login nft proxy setlanguage share socks web www "
    "msg iv bg phone passport resolve privatepost".split()
)
_TIMESTAMP = re.compile(
    r"[0-9]+|[0-9]+(?::|%3[aA])[0-9]{1,2}|(?:[0-9]+h)?(?:[0-9]{1,2}m)?[0-9]{1,2}s"
)
_ERROR = "Invalid Telegram message link"
# https://core.telegram.org/api/bots/ids#supergroup-channel-ids
_MAX_CHANNEL_ID = 997_852_516_352


@dataclass(frozen=True, slots=True)
class Link:
    """Peer is a username or a positive, unmarked MTProto channel ID."""

    peer: str | int
    message_id: int
    thread_id: int | None = None
    comment_id: int | None = None
    single: bool = False

    @property
    def url(self) -> str:
        target = f"c/{self.peer}" if isinstance(self.peer, int) else self.peer
        if self.thread_id is not None:
            target += f"/{self.thread_id}"
        flags = ["single"] if self.single else []
        if self.comment_id is not None:
            flags.append(f"comment={self.comment_id}")
        query = "?" + "&".join(flags) if flags else ""
        return f"https://t.me/{target}/{self.message_id}{query}"


def _number(value: str, maximum: int = 2**31 - 1) -> int:
    if not re.fullmatch(r"[1-9][0-9]{0,11}", value) or int(value) > maximum:
        raise ValueError(_ERROR)
    return int(value)


def _username(value: str) -> str:
    name = value.lower()
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,30}[a-z0-9]", name) or name in _RESERVED:
        raise ValueError(_ERROR)
    return name


def parse_link(value: str) -> Link:
    """Read a single post target. Playback time is validated but doesn't change it."""
    if not isinstance(value, str) or len(value) > 2048 or not value.isascii():
        raise ValueError(_ERROR)
    path, _, query = value.partition("?")
    params = {}
    if query:
        for field in query.split("&"):
            key, _, item = field.partition("=")
            if key in params:
                raise ValueError(_ERROR)
            params[key] = item

    peer: str | int
    if path.lower() == "tg://resolve":
        peer = _username(params.pop("domain", ""))
        post = params.pop("post", "")
    elif path.lower() == "tg://privatepost":
        peer = _number(params.pop("channel", ""), _MAX_CHANNEL_ID)
        post = params.pop("post", "")
    elif match := _WEB.fullmatch(path):
        if match["channel"]:
            peer = _number(match["channel"], _MAX_CHANNEL_ID)
        else:
            peer = _username(match["username"])
        post = match["post"]
        if match["thread"]:
            if "thread" in params:
                raise ValueError(_ERROR)
            params["thread"] = match["thread"]
    else:
        raise ValueError(_ERROR)

    if params.keys() - {"single", "thread", "comment", "t"}:
        raise ValueError(_ERROR)
    if "single" in params and params["single"] not in {"", "1"}:
        raise ValueError(_ERROR)
    if "t" in params and not _TIMESTAMP.fullmatch(params["t"]):
        raise ValueError(_ERROR)
    return Link(
        peer=peer,
        message_id=_number(post),
        thread_id=_number(params["thread"]) if "thread" in params else None,
        comment_id=_number(params["comment"]) if "comment" in params else None,
        single="single" in params,
    )
