"""An account-scoped metadata snapshot and a lazy, serialized network connection."""

import hashlib
import json
import time
from contextlib import AsyncExitStack, asynccontextmanager

from telethon import errors, utils
from telethon import types as t

from . import discovery, session

TTL = 12 * 3600
USERNAME_TTL = 1800
MAX_PAGES = 128


class Cooldown(Exception):
    pass


class Catalog:
    def __init__(self, state, connect):
        self.state = state
        self.connect = connect
        self.client = None
        self.changed = False

    async def api(self):
        if self.client is None:
            remaining = self.state.get("retry_at", 0) - time.time()
            if remaining > 0:
                raise Cooldown(int(remaining) + 1)
            self.client = await self.connect()
        return self.client

    async def __call__(self, request):
        result = await (await self.api())(request)
        for chat in getattr(result, "chats", ()):
            if isinstance(chat, t.Channel) and discovery._supported(chat):
                self.put(
                    f"id:{chat.id}",
                    {
                        "hash": chat.access_hash,
                        "names": discovery._names(chat),
                        "forum": bool(chat.forum),
                    },
                )
        return result

    def username(self, peer):
        if isinstance(peer, t.InputPeerChannel):
            info = self.read(f"id:{peer.channel_id}", USERNAME_TTL)
            if info and info["names"]:
                return info["names"][0]
        return None

    def read(self, key, ttl=TTL):
        entry = self.state.get("entries", {}).get(key)
        if entry and 0 <= time.time() - entry["at"] < ttl:
            return entry["value"]
        return None

    def put(self, key, value):
        now = time.time()
        entries = self.state.setdefault("entries", {})
        for k in list(entries):
            if not 0 <= now - entries[k]["at"] < TTL:
                del entries[k]
        if len(entries) >= MAX_PAGES and key not in entries:
            del entries[min((k for k in entries if k != "dialogs"), key=lambda k: entries[k]["at"])]
        entries[key] = {"at": now, "value": value}
        self.changed = True
        return value

    async def directory(self):
        if (result := self.read("dialogs")) is None:
            result = self.put("dialogs", await discovery.dialogs(await self.api()))
            # A later page may revoke an entity already collected on an earlier one.
            self.forget_denied()
        return result

    def forget_denied(self):
        """Drop only confirmed denials, preserving other rows and their original TTL."""
        denied = getattr(self.client, "denied", None)
        if not denied:
            return
        marked = {utils.get_peer_id(t.PeerChannel(i)) for i in denied}
        ids = {f"id:{i}" for i in denied}
        topics = tuple(f"topics:{i}:" for i in marked)
        entries = self.state.get("entries", {})
        for key, entry in list(entries.items()):
            if key in ids or key.startswith(topics):
                del entries[key]
                self.changed = True
            elif key == "dialogs" or key.startswith("public:"):
                rows = entry["value"][0] if key == "dialogs" else entry["value"]["chats"]
                kept = [row for row in rows if row.get("chat", row)["id"] not in marked]
                if len(kept) != len(rows):
                    rows[:] = kept
                    self.changed = True

    async def resolve(self, ref):
        target = discovery._reference(ref)
        if isinstance(target, str):
            for k in self.state.get("entries", {}):
                if k.startswith("id:") and (row := self.read(k, USERNAME_TTL)):
                    if target in [s.lower() for s in row["names"]]:
                        return t.InputPeerChannel(int(k[3:]), row["hash"])
            recent = self.read("dialogs", USERNAME_TTL)
            if recent:
                for row in recent[0]:
                    if row["hash"] is not None and target in [s.lower() for s in row["names"]]:
                        return t.InputPeerChannel(
                            utils.resolve_id(row["chat"]["id"])[0], row["hash"]
                        )
            return await discovery.resolve_peer(self, ref)
        if isinstance(target, t.PeerChannel) and (info := self.read(f"id:{target.channel_id}")):
            return t.InputPeerChannel(target.channel_id, info["hash"])
        return await discovery.resolve_peer(self, ref)

    async def chats(self, query, limit, public):
        if not public:
            return await discovery.find_chats(self, query, limit)
        key = "public:" + digest(query.strip().removeprefix("@").casefold())
        cached = self.read(key, USERNAME_TTL)
        if cached is None:
            cached = self.put(key, await discovery.find_chats(self, query, 100, public=True))
        return {
            **cached,
            "chats": cached["chats"][:limit],
            "truncated": cached["truncated"] or len(cached["chats"]) > limit,
        }

    async def topics(self, chat, query, limit, **offsets):
        peer = await self.resolve(chat)
        prefix = f"topics:{utils.get_peer_id(peer)}:"
        query = query.strip()
        if not any(offsets.values()) and (all_topics := self.read(prefix + "all")) is not None:
            hits = [t for t in all_topics if query.casefold() in t["title"].casefold()]
            if len(hits) <= limit:
                return {"topics": hits, "total": len(hits), "truncated": False, "next_offset": None}
        key = prefix + digest([query.casefold(), limit, offsets])
        if (cached := self.read(key)) is not None:
            return cached
        result = await discovery.find_topics(self, peer, query, limit, **offsets)
        if name := self.username(peer):
            for topic in result["topics"]:
                topic["url"] = f"https://t.me/{name}/{topic['id']}"
        if not query and not any(offsets.values()) and len(result["topics"]) == result["total"]:
            self.put(prefix + "all", result["topics"])
        return self.put(key, result)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


@asynccontextmanager
async def request():
    if not session.profile_path().exists():
        raise session.LoginRequired
    async with session.exclusive(), AsyncExitStack() as stack:
        profile = session.load()
        if not profile.get("session"):
            raise session.LoginRequired
        scope = digest(profile["session"])
        path = session.data_dir() / "directory.dpapi"
        state = session.read_protected(path)
        if state.get("scope") != scope:
            state = {"scope": scope}

        async def connect():
            client = await stack.enter_async_context(session.connection(profile))
            if not client._self_id:
                raise session.LoginRequired
            return client

        catalog = Catalog(state, connect)
        try:
            yield catalog
        except (errors.FloodWaitError, errors.FloodPremiumWaitError) as exc:
            state["retry_at"] = time.time() + exc.seconds
            catalog.changed = True
            raise Cooldown(exc.seconds) from None
        finally:
            catalog.forget_denied()
            if catalog.changed:
                session.write_protected(path, state)
