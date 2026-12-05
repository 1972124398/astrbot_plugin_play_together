import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
AVAILABLE = all(importlib.util.find_spec(name) is not None for name in ("astrbot", "aiohttp", "dashscope"))
if AVAILABLE:
    import dashscope
    import httpx
    from astrbot_plugin_play_together.dashscope_voice import DashScopeASR, DashScopeConnection, DashScopeTTS
    from astrbot_plugin_play_together.framework import ActionError
    from astrbot_plugin_play_together.web_voice import WebVoice


@unittest.skipUnless(AVAILABLE, "Requires AstrBot and DashScope SDK")
class DashScopeVoiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.origin = "test:FriendMessage:person"
        self.native = Mock(provider_config={"type": "dashscope_tts", "api_key": "native-key",
                                            "dashscope_tts_voice": "native-voice"})
        self.native.get_model.return_value = "cosyvoice-v3-flash"
        self.context = SimpleNamespace(get_using_stt_provider_async=AsyncMock(),
                                       get_using_tts_provider_async=AsyncMock(return_value=self.native))
        self.config = {}
        self.voice = WebVoice(SimpleNamespace(plugin=SimpleNamespace(context=self.context, config=self.config)))

    async def test_asr_selects_alibaba_and_keeps_only_final_sentences(self):
        self.config["web_dashscope_asr_model"] = "fun-asr-realtime"
        provider = await self.voice.provider(self.origin, "asr")
        self.context.get_using_stt_provider_async.assert_not_awaited()

        def event(**sentence):
            return {"payload": {"output": {"sentence": sentence}}}

        def recognize_file(path, **kwargs):
            self.assertEqual(Path(path).read_bytes(), b"original wav")
            self.assertEqual(kwargs, {"model": "fun-asr-realtime", "format": "wav", "sample_rate": 16000})
            return iter([{"payload": None}, event(text="开"), event(text="开局", end_time=100),
                         event(text="保持连接", heartbeat=True, end_time=200), event(text="准备好了", sentence_end=True)])

        with patch("dashscope.Client") as client:
            client.return_value.__enter__.return_value.audio.asr.recognize_file = recognize_file
            self.assertEqual(await provider.transcribe(b"original wav", 16000), "开局 准备好了")
            self.assertEqual(client.call_args.kwargs["api_key"], "native-key")

    async def test_cosyvoice_override_does_not_change_the_native_voice_or_key(self):
        self.config.update(web_dashscope_voice="my-custom-voice", web_dashscope_api_key="plugin-key")
        provider = await self.voice.provider(self.origin, "tts")
        self.assertIsInstance(provider, DashScopeTTS)
        with patch("dashscope.Client") as client:
            synthesize = client.return_value.__enter__.return_value.audio.tts.synthesize
            synthesize.return_value = b"ID3test-audio"
            self.assertEqual(await provider.synthesize("玩一局", 128), (b"ID3test-audio", "audio/mpeg"))
            synthesize.assert_called_once_with("玩一局", model="cosyvoice-v3-flash", voice="my-custom-voice",
                                               format="mp3", sample_rate=24000)
            self.assertEqual(client.call_args.kwargs["api_key"], "plugin-key")
        self.assertEqual(self.native.provider_config["dashscope_tts_voice"], "native-voice")
        self.assertEqual(self.native.provider_config["api_key"], "native-key")
        self.config.clear()
        self.assertIs(await self.voice.provider(self.origin, "tts"), self.native)

    async def test_qwen_requests_the_explicit_voice_through_the_sdk_http_route(self):
        import base64
        import json

        audio = b"RIFFfake WAV"

        async def handler(request):
            self.assertEqual(request.url.path, "/api/v1/services/aigc/multimodal-generation/generation")
            self.assertEqual(request.headers["Authorization"], "Bearer plugin-key")
            self.assertEqual(json.loads(request.content),
                             {"model": "qwen3-tts-flash", "input": {"text": "你好", "voice": "Cherry"}})
            return httpx.Response(200, json={"output": {"audio": {"data": base64.b64encode(audio).decode()}}})

        self.config.update(web_dashscope_tts_model="qwen3-tts-flash", web_dashscope_voice="Cherry",
                           web_dashscope_api_key="plugin-key")
        provider = await self.voice.provider(self.origin, "tts")
        client_class = dashscope.AsyncClient
        with patch("dashscope.AsyncClient", side_effect=lambda **opts: client_class(
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), **opts,
        )):
            self.assertEqual(await provider.synthesize("你好", 128), (audio, "audio/wav"))

    async def test_reports_missing_voice_or_credentials_with_a_configuration_message(self):
        self.context.get_using_tts_provider_async.return_value = None
        self.config["web_dashscope_tts_model"] = "cosyvoice-v3-flash"
        with self.assertRaisesRegex(ActionError, "音色 ID"):
            await self.voice.provider(self.origin, "tts")
        with patch.dict("os.environ", {"DASHSCOPE_API_KEY": ""}):
            self.config["web_dashscope_voice"] = "longanyang"
            with self.assertRaisesRegex(ActionError, "API Key"):
                await self.voice.provider(self.origin, "tts")
        self.config["web_dashscope_asr_model"] = "paraformer-realtime-8k-v2"
        with self.assertRaisesRegex(ActionError, "16 kHz"):
            await self.voice.provider(self.origin, "asr")
