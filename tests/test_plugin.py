import asyncio
import importlib.util
import json
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
SDK_AVAILABLE = importlib.util.find_spec("astrbot") is not None
if SDK_AVAILABLE:
    from astrbot.api.event import AstrMessageEvent
    from astrbot.api.platform import AstrBotMessage, MessageMember, MessageType
    from astrbot.api.provider import ProviderRequest
    from astrbot.core.platform.astrbot_message import Group
    from astrbot.core.platform.platform_metadata import PlatformMetadata
    from astrbot_plugin_play_together.main import PlayTogether
    from astrbot_plugin_play_together.state import Target


@unittest.skipUnless(SDK_AVAILABLE, "Requires AstrBot SDK")
class PluginTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.messages = []
        self.origin = "test:FriendMessage:person"
        self.context = SimpleNamespace(get_config=lambda **_: {"plugin_set": ["*"]})
        with patch("astrbot_plugin_play_together.main.StarTools.get_data_dir", return_value=Path(self.folder.name)):
            self.plugin = PlayTogether(self.context, {"model_voice": False, "targets": [self.origin], "active_start_hour": 0, "active_end_hour": 0})

        async def send(origin, text):
            self.messages.append((origin, text))
            return True

        self.plugin.runtime = SimpleNamespace(
            event_scope=lambda event: event.unified_msg_origin if not event.get_group_id() else "test:group:" + event.get_group_id(),
            scope=lambda origin: "test:group:" + origin.split(":", 2)[2] if "GroupMessage" in origin else origin,
            platform=lambda origin: (None, SimpleNamespace(meta=lambda: PlatformMetadata("test", "test", "test"))),
            view=AsyncMock(return_value=SimpleNamespace()), generate=AsyncMock(return_value="突然，门自己变成了一只小鸭子。"),
            send=AsyncMock(side_effect=send), enabled=AsyncMock(return_value=True),
            companion_touch=lambda *args: None, companion_busy=lambda: False,
            social=lambda origin: ({}, 1, False), mood=lambda: {},
        )

    async def asyncTearDown(self):
        await self.plugin.terminate()
        self.folder.cleanup()

    def event(self, text="", user="person", group=""):
        obj = AstrBotMessage()
        obj.type = MessageType.GROUP_MESSAGE if group else MessageType.FRIEND_MESSAGE
        obj.self_id = "bot"
        obj.session_id = group or user
        obj.message_id = uuid.uuid4().hex
        obj.message = []
        obj.sender = MessageMember(user, user)
        obj.message_str = text
        obj.group = Group(group) if group else None
        event = AstrMessageEvent(text, obj, PlatformMetadata("test", "test", "test"), obj.session_id)
        return event

    async def drain(self):
        for _ in range(20):
            tasks = [task for task in self.plugin.workers.values() if not task.done()]
            if tasks:
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 2)
            await asyncio.sleep(0)
            if not self.plugin.queues and not self.plugin.workers:
                return
        self.fail("Game queue did not finish")

    async def start(self, game="number", group=""):
        event = self.event("/play", group=group)
        room = self.plugin.create_room(self.plugin.runtime.event_scope(event), event.unified_msg_origin,
                                       game, event.get_sender_id(), event.get_sender_name())
        await self.drain()
        return self.plugin.state.rooms[room.scope]
