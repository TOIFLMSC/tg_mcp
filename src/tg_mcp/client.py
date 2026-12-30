"""Guard read responses before Telethon converts them into dialogs or messages."""

from telethon import TelegramClient, errors, functions, utils
from telethon import types as t


def _filter_dialogs(result):
    # custom.Dialog requires an input peer even for rows the directory ignores.
    # Leave dialog count/order intact for Telethon's page-size and seen-ID checks.
    skipped = set()
    for entity in [*result.chats, *result.users]:
        # A forbidden peer is convertible, but can't safely anchor the next page.
        if isinstance(result, t.messages.DialogsSlice) and isinstance(entity, t.ChannelForbidden):
            skipped.add(utils.get_peer_id(entity))
        if (
            isinstance(entity, (t.Channel, t.Community, t.User))
            and (entity.min or entity.access_hash is None)
            and not getattr(entity, "is_self", False)
        ):
            skipped.add(utils.get_peer_id(entity))
    if skipped:
        result.chats = [c for c in result.chats if utils.get_peer_id(c) not in skipped]
        result.users = [u for u in result.users if utils.get_peer_id(u) not in skipped]
        # The offset message and the offset peer must describe the same dialog.
        result.messages = [
            m for m in result.messages if m.peer_id and utils.get_peer_id(m.peer_id) not in skipped
        ]


class ReadClient(TelegramClient):
    """One instance per request. Only explicit access denials affect cached metadata."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.denied = set()

    async def __call__(self, request, *args, **kwargs):
        peer = getattr(request, "peer", None)
        if isinstance(request, functions.channels.GetMessagesRequest):
            peer = request.channel
        try:
            result = await super().__call__(request, *args, **kwargs)
        except errors.ChannelPrivateError:
            # A discussion lookup can fail because of the linked group alone.
            if isinstance(peer, (t.InputChannel, t.InputPeerChannel)) and not isinstance(
                request, functions.messages.GetDiscussionMessageRequest
            ):
                self.denied.add(peer.channel_id)
            raise

        blocked = {
            c.id for c in getattr(result, "chats", None) or () if isinstance(c, t.ChannelForbidden)
        }
        self.denied.update(blocked)
        if isinstance(peer, (t.InputChannel, t.InputPeerChannel)) and peer.channel_id in blocked:
            raise ChannelUnavailable
        if isinstance(request, functions.messages.GetDialogsRequest):
            _filter_dialogs(result)
        return result


class ChannelUnavailable(LookupError):
    pass
