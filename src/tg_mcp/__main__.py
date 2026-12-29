import argparse
import asyncio
import logging
import os
from pathlib import Path

from telethon import errors

from .session import login, reader


async def check():
    async with reader():
        print("TG MCP: connected")


def main():
    parser = argparse.ArgumentParser(
        description="Read-only Telegram API tools for local MCP clients"
    )
    parser.add_argument("command", choices=["serve", "login", "check"], default="serve", nargs="?")
    args = parser.parse_args()
    logging.getLogger("telethon").setLevel(logging.CRITICAL)
    if args.command == "serve":
        # FastMCP reads .env in cwd. Never inherit project-local configuration.
        os.chdir(Path(__file__).resolve().parent)
        from .server import mcp

        mcp.run(transport="stdio")
        return
    try:
        asyncio.run(login() if args.command == "login" else check())
    except errors.FloodWaitError as error:
        raise SystemExit(f"Telegram rate limit. Retry in {error.seconds}s.") from None
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except Exception as error:
        raise SystemExit(
            f"TG MCP: {type(error).__name__}. Check connection or run tg-mcp login."
        ) from None


if __name__ == "__main__":
    main()
