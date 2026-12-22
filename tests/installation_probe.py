import asyncio
import json
import os
import shutil
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

root = Path(sys.argv[1]).resolve()
source = Path(sys.argv[2]).resolve()
destination = root / "data/plugins/astrbot_plugin_play_together"
destination.parent.mkdir(parents=True)
shutil.copytree(source, destination, ignore=shutil.ignore_patterns(".git", "__pycache__", "data", ".venv"))
config_file = root / "data/config/astrbot_plugin_play_together_config.json"
config_file.parent.mkdir(parents=True, exist_ok=True)
config_file.write_text(json.dumps({"games": ["number", "rps", "story"], "rps_best_of": 3}), encoding="utf-8")
os.environ["ASTRBOT_ROOT"] = str(root)
sys.path.insert(0, str(root))

from astrbot.api.event import AstrMessageEvent
from astrbot.api.platform import AstrBotMessage, MessageMember, MessageType
from astrbot.core import LogBroker, db_helper
from astrbot.core.core_lifecycle import AstrBotCoreLifecycle
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.star.star_handler import star_handlers_registry


def incoming(text, identifier):
    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.session_id = "person"
    message.message_id = identifier
    message.self_id = "bot"
    message.sender = MessageMember("person", "朋友")
    message.message = []
    message.message_str = text
    return AstrMessageEvent(text, message, PlatformMetadata("probe", "probe", "probe"), "person")


async def drain(instance):
    for _ in range(10):
        tasks = list(instance.workers.values())
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.sleep(0)
        if not instance.workers and not instance.queues:
            return
    raise AssertionError("Game workers did not settle")


async def main():
    core = AstrBotCoreLifecycle(LogBroker(), db_helper)
    with patch("astrbot.core.core_lifecycle.update_llm_metadata", AsyncMock()):
        await core.initialize()
    metadata = next(star for star in core.star_context.get_all_stars() if star.name == "astrbot_plugin_play_together")
    instance = metadata.star_cls
    assert instance is not None and metadata.activated
    assert metadata.config["targets"] == [] and metadata.config.schema["targets"]["_special"] == "umo"
    assert metadata.config["games"] == ["number", "story", "serial_story", "roleplay", "coin_cast", "fortune"]
    assert "rps_best_of" not in metadata.config
    assert "rps" not in json.loads(config_file.read_text(encoding="utf-8-sig"))["games"]
    tool = core.star_context.get_llm_tool_manager().get_func("play_together_turn")
    assert tool is not None and "action" in tool.parameters["properties"]
    workshop = core.star_context.get_llm_tool_manager().get_func("play_together_workshop")
    assert workshop is not None and "value" in workshop.parameters["properties"]
    handlers = star_handlers_registry.get_handlers_by_module_name(metadata.module_path)
    assert not any(item.handler_name in {"game_input", "observe_input"} for item in handlers)
    instance.config["model_voice"] = False
    instance.runtime.send = AsyncMock(return_value=True)
    event = incoming("/play", "entry")
    replies = [item async for item in instance.play(event, "number")]
    assert replies and not instance.state.rooms and not event.is_stopped()
    import aiohttp
    instance.config.update(web_enabled=True, web_port=0, web_public_url="http://127.0.0.1:8765")
    instance.config.save_config()
    await instance.web.start()
    assert instance.web.available, instance.web.error
    port = instance.web.site._server.sockets[0].getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    link = await instance.room_link(event, "number")
    assert not instance.state.rooms
    room = instance.create_room(instance.runtime.event_scope(event), event.unified_msg_origin,
                                "number", event.get_sender_id(), event.get_sender_name())
    await drain(instance)
    room = instance.state.rooms[room.scope]
    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as client:
        async with client.get(base + "/assets/app.js") as response:
            assert response.status == 200
        async with client.post(base + "/api/session", json={"token": link.split("#")[1]}) as response:
            assert response.status == 200
            assert (await response.json())["room"]["id"] == room.uid
    previous = instance
    instance.config["games"] = ["number", "story"]
    instance.config.save_config()
    success, error = await core.plugin_manager.reload(metadata.name)
    assert success, error
    assert previous.scheduler.done() and previous.saver.done()
    assert previous.web.runner is None
    current = next(star for star in core.star_context.get_all_stars() if star.name == metadata.name).star_cls
    assert current.web.available
    assert current.games() == ["number", "story"]
    port = current.web.site._server.sockets[0].getsockname()[1]
    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as client:
        async with client.post(f"http://127.0.0.1:{port}/api/session", json={"token": link.split("#")[1]}) as response:
            assert response.status == 200
            assert (await response.json())["room"]["id"] == room.uid
    await core.stop()
    print(json.dumps({"loaded": True, "native_configuration": True, "web_only_entry": True,
                      "web_game_opening": True, "hot_reload": True, "web_hot_reload": True}))


asyncio.run(main())
