import asyncio
from pathlib import Path

import pytest
from telethon import errors
from telethon.client.downloads import DownloadMethods
from telethon.tl import types as t

from tg_mcp import media
from tg_mcp.media import MediaError, download


def message(attachment, **fields):
    return t.Message(123, t.PeerChannel(30), media=attachment, **fields)


def document(size, **fields):
    attributes = [t.DocumentAttributeFilename("../../secret.exe")]
    doc = t.Document(30, 1, b"ref", None, "image/png", size, 1, attributes)
    return message(t.MessageMediaDocument(document=doc), **fields)


class Client:
    def __init__(self, *chunks):
        self.chunks = chunks
        self.called = False

    async def download_media(self, message, *, file, thumb):
        self.called = True
        assert thumb is None
        for chunk in self.chunks:
            if isinstance(chunk, BaseException):
                raise chunk
            file.write(chunk)
        return file


@pytest.mark.parametrize(
    "data, extension",
    [
        (b"MZ executable", ".bin"),
        (b"<html>script</html>", ".bin"),
        (b"\x89PNG\r\n\x1a\nimage", ".png"),
        (b"RIFF1234WEBP", ".webp"),
        (b"\x00\x00\x00\x18ftypisom", ".mp4"),
        (b"OggSvoice", ".ogg"),
        (b"%PDF-1.5", ".pdf"),
    ],
)
async def test_uses_only_server_directory_and_magic(tmp_path, data, extension):
    directory = tmp_path / "files"
    client = Client(data[:2], data[2:])
    post = document(len(data))
    first = await download(client, post, directory)
    second = await download(client, post, directory)
    path = Path(first["path"])
    assert path.is_absolute() and path.parent == directory
    assert path.suffix == extension and "secret" not in path.name
    assert path != Path(second["path"])
    assert await asyncio.to_thread(path.read_bytes) == data
    assert first["size"] == len(data)
    assert set(directory.iterdir()) == {path, Path(second["path"])}


@pytest.mark.parametrize("message_flag, chat_flag", [(False, False), (True, False), (False, True)])
async def test_telethon_cached_still_photo_without_network(tmp_path, message_flag, chat_flag):
    data = b"\xff\xd8\xffimage"
    photo = t.Photo(
        1,
        2,
        b"ref",
        None,
        [t.PhotoCachedSize("s", 1, 1, b"low"), t.PhotoCachedSize("x", 10, 10, data)],
        3,
        video_sizes=[t.VideoSize("v", 10, 10, 1024)],
    )
    post = message(t.MessageMediaPhoto(photo=photo), noforwards=message_flag)
    post._chat = t.Channel(30, "Group", t.ChatPhotoEmpty(), None, noforwards=chat_flag)
    result = await download(DownloadMethods(), post, tmp_path)
    path = Path(result["path"])
    assert path.suffix == ".jpg" and await asyncio.to_thread(path.read_bytes) == data


@pytest.mark.parametrize(
    "post",
    [
        document(media.MAX_BYTES + 1),
        document(0),
        document(1, noforwards=True, ttl_period=2),
        document(1, ttl_period=2),
        message(t.MessageMediaPhoto(ttl_seconds=1)),
        message(t.MessageMediaContact("123", "", "", "", 3)),
        message(t.MessageMediaWebPage(t.WebPage(1, "https://example.test", "url", 0))),
        message(t.MessageMediaPhoto(photo=t.PhotoEmpty(1))),
        message(None),
    ],
)
async def test_reject_before_request(tmp_path, post):
    client = Client(b"x")
    with pytest.raises(MediaError):
        await download(client, post, tmp_path)
    assert not client.called
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("message_flag, chat_flag", [(True, False), (False, True), (True, True)])
async def test_noforwards_video_download(tmp_path, message_flag, chat_flag):
    data = b"\x00\x00\x00\x18ftypisom" + b"video"
    video = t.Document(
        30, 1, b"ref", None, "video/mp4", len(data), 1, [t.DocumentAttributeVideo(1, 16, 16)]
    )
    post = message(t.MessageMediaDocument(document=video), noforwards=message_flag)
    post._chat = t.Channel(30, "Group", t.ChatPhotoEmpty(), None, noforwards=chat_flag)
    result = await download(Client(data[:8], data[8:]), post, tmp_path)
    path = Path(result["path"])
    assert path.parent == tmp_path and path.suffix == ".mp4"
    assert result["size"] == len(data)
    assert await asyncio.to_thread(path.read_bytes) == data


async def test_stream_limit_and_exact_boundary(tmp_path, monkeypatch):
    assert media.MAX_BYTES == 50 * 1024 * 1024
    monkeypatch.setattr(media, "MAX_BYTES", 3)
    with pytest.raises(MediaError, match="50 MiB"):
        await download(Client(b"aa", b"bb"), document(3), tmp_path)
    assert not list(tmp_path.iterdir())
    assert (await download(Client(b"aaa"), document(3), tmp_path))["size"] == 3


@pytest.mark.parametrize(
    "failure, expected",
    [
        (b"", MediaError),
        (RuntimeError("sensitive detail"), MediaError),
        (asyncio.CancelledError(), asyncio.CancelledError),
        (errors.FloodWaitError(None, capture=45), errors.FloodWaitError),
        (errors.ChannelPrivateError(None), errors.ChannelPrivateError),
        (OSError("disk error"), OSError),
    ],
)
async def test_interrupted_transfer_never_publishes(tmp_path, failure, expected):
    with pytest.raises(expected) as caught:
        await download(Client(b"first", failure), document(10), tmp_path)
    assert "sensitive detail" not in str(caught.value)
    assert not list(tmp_path.iterdir())


async def test_no_clobber_or_leftover_on_publish_error(tmp_path, monkeypatch):
    name = media.uuid4()
    collision = tmp_path / (name.hex + ".bin")
    await asyncio.to_thread(collision.write_bytes, b"original")
    monkeypatch.setattr(media, "uuid4", lambda: name)
    with pytest.raises(FileExistsError):
        await download(Client(b"other"), document(5), tmp_path)
    assert await asyncio.to_thread(collision.read_bytes) == b"original"
    assert list(tmp_path.iterdir()) == [collision]
