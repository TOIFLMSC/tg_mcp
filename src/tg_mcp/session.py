"""One Windows user, one encrypted profile, one active Telegram connection."""

import asyncio
import getpass
import json
import os
import re
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

import qrcode
from filelock import FileLock
from telethon import TelegramClient, errors
from telethon.sessions import StringSession

from .client import ReadClient


class LoginRequired(Exception):
    pass


def data_dir() -> Path:
    if os.name != "nt":
        raise LoginRequired
    return Path(os.environ["LOCALAPPDATA"]) / "tg-mcp"


def profile_path() -> Path:
    return data_dir() / "account.dpapi"


def load() -> dict:
    return read_protected(profile_path())


def read_protected(path: Path) -> dict:
    import win32crypt

    if not path.exists():
        return {}
    _, raw = win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 1)
    return json.loads(raw)


def save(api_id: int, api_hash: str, session: str = "") -> None:
    if not (0 < api_id < 2**31 and re.fullmatch("[0-9a-fA-F]{32}", api_hash)):
        raise ValueError("Invalid application credentials")
    write_protected(profile_path(), dict(api_id=api_id, api_hash=api_hash, session=session))


def write_protected(path: Path, value: dict):
    import win32crypt

    raw = json.dumps(value, ensure_ascii=False).encode()
    protected = win32crypt.CryptProtectData(raw, "tg-mcp", None, None, None, 1)
    directory = data_dir()
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temp:
        temp.write(protected)
    try:
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


@asynccontextmanager
async def exclusive():
    directory = data_dir()
    directory.mkdir(parents=True, exist_ok=True)
    lock = FileLock(directory / "session.lock")
    async with asyncio.timeout(15):
        while not lock.is_locked:
            try:
                lock.acquire(blocking=False)
            except TimeoutError:
                await asyncio.sleep(0.15)
    try:
        yield
    finally:
        lock.release()


@asynccontextmanager
async def connection(profile: dict, *, login: bool = False):
    client_type = TelegramClient if login else ReadClient
    client = client_type(
        StringSession(profile.get("session") or None),
        profile["api_id"],
        profile["api_hash"],
        device_model="TG MCP Desktop",
        app_version="0.1.0",
        receive_updates=login,
        connection_retries=1,
        request_retries=1,
        flood_sleep_threshold=0,
        raise_last_call_error=True,
    )
    try:
        await client.connect()
        yield client
    finally:
        await client.disconnect()


@asynccontextmanager
async def reader():
    if not profile_path().exists():
        raise LoginRequired
    async with exclusive():
        profile = load()
        if not profile.get("session"):
            raise LoginRequired
        async with connection(profile) as client:
            if not client._self_id:
                raise LoginRequired
            yield client


def clear_console():
    # Never print a QR into an MCP pipe or a redirected log.
    if os.name == "nt":
        os.system("cls")


async def login():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise LoginRequired
    async with exclusive():
        profile = load()
        if not profile:
            api_id = await asyncio.to_thread(input, "Telegram API ID: ")
            profile = dict(api_id=int(api_id), api_hash=getpass.getpass("API hash: ").strip())
            if not re.fullmatch("[0-9a-fA-F]{32}", profile["api_hash"]):
                raise ValueError("Invalid API hash")
        async with connection(profile, login=True) as client:
            if await client.is_user_authorized():
                print("TG MCP is already connected.")
                return
            for _ in range(20):
                code = await client.qr_login()
                qr = qrcode.QRCode(border=4)
                qr.add_data(code.url)
                clear_console()
                print("TG MCP | Telegram API | Settings > Devices > Link Desktop Device")
                qr.print_ascii(invert=True)
                try:
                    await code.wait()
                except TimeoutError:
                    continue
                except errors.SessionPasswordNeededError:
                    clear_console()
                    for attempt in range(3):
                        try:
                            await client.sign_in(
                                password=getpass.getpass("Telegram 2FA password: ")
                            )
                            break
                        except errors.PasswordHashInvalidError:
                            if attempt == 2:
                                raise
                finally:
                    clear_console()
                if not await client.is_user_authorized():
                    raise LoginRequired
                save(profile["api_id"], profile["api_hash"], client.session.save())
                print("Connected. You can now use TG MCP in Codex and Amp.")
                return
            raise TimeoutError
