"""Download one direct attachment. All file contents remain untrusted."""

import os
import tempfile
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from telethon import TelegramClient, errors
from telethon.tl import types as t

from .content import is_disappearing

MAX_BYTES = 50 * 1024 * 1024


class MediaError(Exception):
    """A safe message for the caller, without Telegram data or local paths."""


class _LimitedBuffer(BytesIO):
    def write(self, data: bytes) -> int:
        if self.tell() + len(data) > MAX_BYTES:
            raise MediaError("Attachment exceeds 50 MiB.")
        return super().write(data)


def _target(message: t.Message) -> tuple[int, str | None]:
    if is_disappearing(message):
        raise MediaError("Disappearing media is unavailable.")
    if message.noforwards or getattr(message.chat, "noforwards", False):
        raise MediaError("Saving this attachment is disabled. Use get_post for its metadata.")
    media = message.media
    if isinstance(media, t.MessageMediaDocument) and isinstance(media.document, t.Document):
        return media.document.size, None
    if isinstance(media, t.MessageMediaPhoto) and isinstance(media.photo, t.Photo):
        # Explicitly select a still image. Otherwise Telethon can prefer a
        # video over the photo whose size we checked, or return a placeholder.
        choices = []
        for size in media.photo.sizes:
            if isinstance(size, t.PhotoSize):
                choices.append((size.size, size.type))
            elif isinstance(size, t.PhotoSizeProgressive) and size.sizes:
                choices.append((max(size.sizes), size.type))
            elif isinstance(size, t.PhotoCachedSize):
                choices.append((len(size.bytes), size.type))
        if choices:
            return max(choices)
    raise MediaError("A direct photo or document attachment is required.")


def _extension(data: bytes) -> str:
    # Use a short allowlist of signatures, never the sender's filename or MIME.
    for magic, suffix in (
        (b"\xff\xd8\xff", ".jpg"),
        (b"\x89PNG\r\n\x1a\n", ".png"),
        (b"GIF87a", ".gif"),
        (b"GIF89a", ".gif"),
        (b"OggS", ".ogg"),
        (b"fLaC", ".flac"),
        (b"%PDF-", ".pdf"),
    ):
        if data.startswith(magic):
            return suffix
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    if data[4:8] == b"ftyp" and data[8:12] in (b"isom", b"mp41", b"mp42", b"avc1"):
        return ".mp4"
    return ".bin"


def _save(directory: Path, data: bytes) -> dict:
    directory = directory.absolute()
    if directory.is_symlink() or directory.is_junction():
        raise MediaError("The download directory must not be a link.")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    destination = directory / (uuid4().hex + _extension(data))
    # Publish only after the entire write (including close) succeeds.
    temp = tempfile.NamedTemporaryFile(dir=directory, suffix=".part", delete=False)
    try:
        with temp:
            if temp.write(data) != len(data):
                raise MediaError("Incomplete local write.")
        # On Windows rename fails if the target exists. POSIX rename replaces it.
        if os.name == "nt":
            os.rename(temp.name, destination)
        else:
            os.link(temp.name, destination)
    finally:
        Path(temp.name).unlink(missing_ok=True)
    return {"path": str(destination), "size": len(data)}


async def download(client: TelegramClient, message: t.Message, directory: Path) -> dict:
    """Save one bounded attachment in a directory controlled by the server."""
    expected, thumb = _target(message)
    if not expected or expected < 0:
        raise MediaError("Attachment size unavailable.")
    if expected > MAX_BYTES:
        raise MediaError("Attachment exceeds 50 MiB.")
    with _LimitedBuffer() as buffer:
        try:
            await client.download_media(message, file=buffer, thumb=thumb)
        except (MediaError, errors.RPCError, OSError):
            raise
        except Exception:
            raise MediaError("Attachment transfer failed.") from None
        if buffer.tell() != expected:
            raise MediaError("Attachment size mismatch.")
        return _save(directory, buffer.getvalue())
