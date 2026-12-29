import pytest

from tg_mcp.links import Link, parse_link


@pytest.mark.parametrize(
    ("value", "expected", "canonical"),
    [
        ("https://t.me/News_room/45", Link("news_room", 45), "news_room/45"),
        ("T.ME/s/News/2/", Link("news", 2), "news/2"),
        ("http://telegram.me/news/3?thread=1", Link("news", 3, 1), "news/1/3"),
        ("telegram.me/news/1/3?single", Link("news", 3, 1, single=True), "news/1/3?single"),
        ("t.me/c/2345678901/3", Link(2345678901, 3), "c/2345678901/3"),
        ("t.me/c/12/2/4?comment=7", Link(12, 4, 2, 7), "c/12/2/4?comment=7"),
        (
            "tg://resolve?post=8&domain=News&comment=42&single&thread=3",
            Link("news", 8, 3, 42, True),
            "news/3/8?single&comment=42",
        ),
        (
            "tg://privatepost?channel=997852516352&post=2147483647&thread=2&single=1",
            Link(997852516352, 2147483647, 2, single=True),
            "c/997852516352/2/2147483647?single",
        ),
    ],
)
def test_message_links(value, expected, canonical):
    link = parse_link(value)
    assert link == expected
    assert link.url == f"https://t.me/{canonical}"
    assert parse_link(link.url) == link


@pytest.mark.parametrize("stamp", ["0", "30", "10:23", "10%3A23", "1h23m10s", "7s"])
def test_playback_time_does_not_change_the_message(stamp):
    assert parse_link(f"t.me/news/4?t={stamp}") == Link("news", 4)


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "t.me/news",
        "t.me/1234/8",
        "t.me/ab-cd/8",
        "t.me/" + "a" * 33 + "/8",
        "t.me/+secret/8",
        "t.me/joinchat/1234",
        "t.me/s/Login/1234",
        "t.me/addstickers/1234",
        "t.me/news/s/13",
        "t.me/s/c/1/8",
        "t.me/c/8",
        "t.me/c/-10012345/8",
        "t.me/c/997852516353/8",
        "t.me/news/0",
        "t.me/news/2147483648",
        "t.me/news/01",
        "t.me/news/٤",
        "t.me/news/4/3/2",
        "t.me//news/4",
        "t.me/news%2F5/8",
        "t.me/news/8#t.me/else/5",
        "t.me/news/8\n",
        "t.m\te/news/8",
        "https://t.me.evil.org/news/8",
        "https://t.me@evil.org/news/8",
        "https://evil.org@t.me/news/8",
        "https://t.me:443/news/8",
        "https://t.me\\@evil.org/news/8",
        "file://t.me/news/8",
        "tg://join?invite=secret",
        "tg://resolve?domain=news",
        "tg://privatepost?post=9&domain=news",
        "tg://resolve?domain=news&post=4&post=9",
        "tg://resolve?domain=news&post=4&channel=5",
        "t.me/news/8?post=2",
        "t.me/news/8?comment=2&comment=3",
        "t.me/news/8?comment=0",
        "t.me/news/8?thread=-1",
        "t.me/news/4/8?thread=4",
        "t.me/news/8?single=false",
        "t.me/news/8?start=secret",
        "t.me/news/8?t=22%26comment=9",
        "t.me/news/8?" + "1" * 4096,
    ],
)
def test_reject_ambiguous_or_non_message_links_without_echoing_input(value):
    with pytest.raises(ValueError, match="^Invalid Telegram message link$"):
        parse_link(value)
