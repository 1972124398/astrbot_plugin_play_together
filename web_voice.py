"""Microphone turns and reply audio for an authenticated web player."""

import asyncio
import io
import mimetypes
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory

from astrbot.api import logger
from astrbot.core.provider.provider import STTProvider, TTSProvider

from .dashscope_voice import DashScopeASR, DashScopeConnection, DashScopeTTS
from .framework import ActionError

VOICE_PATH = "/api/games/chat/voice"
# Keep every HTTP body within the existing cloud relay's 32 KiB limit.
PART_SIZE = 30 * 1024
SAMPLE_RATE = 16000
MAX_WAV_SIZE = 44 + SAMPLE_RATE * 2 * 12
MAX_REPLY_SIZE = 4 * 1024 * 1024


def standalone_mode(request):
    return request.query.get("mode") == "voice"


@dataclass
class Recording:
    identifier: str
    size: int
    expires: float
    parts: dict[int, bytes] = field(default_factory=dict)


class WebVoice:
    def __init__(self, service):
        self.service = service
        self.plugin = service.plugin
        self.recordings = {}
        self.speaking = set()

    def enabled(self, standalone):
        key = "web_voice_enabled" if standalone else "web_game_voice_enabled"
        return self.plugin.config.get(key, True)

    def check_player(self, access, standalone):
        if not self.enabled(standalone) or self.plugin.closing:
            raise ActionError("小屋语音暂不可用，可以继续打字。", 503)
        room = self.plugin.state.rooms.get(access.scope)
        has_other_player = room and room.player_id and room.player_id != access.player_id
        if not access.player_id or (has_other_player and not standalone):
            raise ActionError("请用自己的邀请链接进入小屋。", 403)

    async def astrbot_provider(self, origin, kind):
        context = self.plugin.context
        if kind == "asr":
            provider_type, default = STTProvider, context.get_using_stt_provider_async
        else:
            provider_type, default = TTSProvider, context.get_using_tts_provider_async
        identifier = str(self.plugin.config.get(f"web_{kind}_provider_id", "") or "").strip()
        if not identifier:
            return await default(umo=origin)
        selected = context.get_provider_by_id(identifier)
        return selected if isinstance(selected, provider_type) else None

    async def provider(self, origin, kind):
        config = self.plugin.config
        model = str(config.get(f"web_dashscope_{kind}_model") or "").strip()
        if kind == "asr":
            if not model:
                return await self.astrbot_provider(origin, kind)
            if not model.startswith(("fun-asr-realtime", "paraformer-realtime")) or "8k" in model:
                raise ActionError("百炼 ASR 请选择支持 16 kHz 的 Fun-ASR-Realtime 或 Paraformer 实时模型。", 409)
        selected = await self.astrbot_provider(origin, "tts")
        native_config = getattr(selected, "provider_config", {})
        is_dashscope = native_config.get("type") == "dashscope_tts"

        if kind == "asr":
            connection = DashScopeConnection.from_config(config, native_config.get("api_key") if is_dashscope else "")
            return DashScopeASR(connection, model)

        voice = str(config.get("web_dashscope_voice") or "").strip()
        if not model and (not is_dashscope or not voice):
            return selected
        native_model = selected.get_model() if is_dashscope else ""
        model = model or native_model
        is_qwen_tts = model.startswith("qwen") and "-tts" in model and "-realtime" not in model
        if not model.startswith("cosyvoice-") and not is_qwen_tts:
            raise ActionError("百炼 TTS 请填写 CosyVoice 或支持文本转语音的千问 TTS 模型 ID。", 409)
        if not voice and model == native_model:
            voice = str(native_config.get("dashscope_tts_voice") or "").strip()
        if not voice:
            raise ActionError("请在插件设置填写该百炼 TTS 模型对应的音色 ID。", 409)
        connection = DashScopeConnection.from_config(config, native_config.get("api_key") if is_dashscope else "")
        return DashScopeTTS(connection, model, voice)

    async def capabilities(self, request):
        access = request[self.service.game_access_key]
        self.check_player(access, standalone_mode(request))
        try:
            async with asyncio.timeout(5):
                stt, tts = await asyncio.gather(
                    self.provider(access.origin, "asr"),
                    self.provider(access.origin, "tts"),
                    return_exceptions=True,
                )
        except Exception as error:  # Provider adapters can raise service-specific errors.
            logger.info("Play Together voice setup failed (%s)", type(error).__name__)
            raise ActionError("语音服务暂时没有接上，可以继续打字。", 503) from None
        settings = {"part_size": PART_SIZE}
        for key, provider in (("listen", stt), ("speak", tts)):
            settings[key] = provider is not None and not isinstance(provider, BaseException)
            if isinstance(provider, ActionError):
                settings[f"{key}_error"] = str(provider)
            elif isinstance(provider, Exception):
                logger.info("Play Together voice setup failed (%s)", type(provider).__name__)
        return self.service.http.json_response(settings)

    async def upload(self, request):
        digest, access = self.service.authenticate(request)
        standalone = standalone_mode(request)
        self.check_player(access, standalone)
        identifier = request.query.get("id", "")
        try:
            size = int(request.query.get("size", ""))
            part = int(request.query.get("part", ""))
        except ValueError:
            raise ActionError("录音分段无效，请重新说一次。", 400) from None
        if (not identifier or len(identifier) > 128 or not 44 < size <= MAX_WAV_SIZE
                or not 0 <= part * PART_SIZE < size or request.content_type != "application/octet-stream"):
            raise ActionError("录音分段无效，请重新说一次。", 400)
        data = await request.read()
        if len(data) != min(PART_SIZE, size - part * PART_SIZE):
            raise ActionError("录音分段不完整，请重新说一次。", 400)
        if self.plugin.state.accesses.get(digest) is not access:
            raise ActionError("邀请已失效，请从原聊天重新进入。", 401)
        self.check_player(access, standalone)
        now = time.monotonic()
        self.recordings = {key: item for key, item in self.recordings.items() if item.expires > now}
        recording = self.recordings.get(digest)
        if part == 0 and (recording is None or recording.identifier != identifier):
            if recording is None and len(self.recordings) >= 32:
                raise ActionError("语音小屋这会儿有点忙，稍等再说。", 503)
            recording = self.recordings[digest] = Recording(identifier, size, now + 90)
        if not recording or recording.identifier != identifier or recording.size != size:
            raise ActionError("录音已失效，请重新说一次。", 409)
        recording.parts[part] = data
        return self.service.http.Response(status=204)

    async def transcribe(self, digest, access, identifier, standalone):
        self.check_player(access, standalone)
        recording = self.recordings.get(digest)
        if not recording or recording.identifier != identifier or recording.expires <= time.monotonic():
            raise ActionError("录音已失效，请重新说一次。", 409)
        count = (recording.size + PART_SIZE - 1) // PART_SIZE
        if len(recording.parts) != count:
            raise ActionError("录音没有传完整，请重新说一次。", 409)
        del self.recordings[digest]
        audio = b"".join(recording.parts[i] for i in range(count))
        try:
            with wave.open(io.BytesIO(audio)) as wav:
                frames = wav.getnframes()
                if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, SAMPLE_RATE):
                    raise ValueError
                if not 0 < frames <= SAMPLE_RATE * 12 or len(wav.readframes(frames)) != 2 * frames:
                    raise ValueError
        except (wave.Error, ValueError, EOFError):
            raise ActionError("录音格式无效，请重新说一次。", 400) from None
        try:
            async with asyncio.timeout(20):
                provider = await self.provider(access.origin, "asr")
                if provider is None:
                    raise ActionError("没有可用的语音识别模型，可以在插件设置选择 ASR。", 409)
                if isinstance(provider, DashScopeASR):
                    text = await provider.transcribe(audio, SAMPLE_RATE)
                else:
                    with TemporaryDirectory(prefix="play-together-voice-") as folder:
                        path = Path(folder) / "speech.wav"
                        path.write_bytes(audio)
                        text = await provider.get_text(str(path))
        except ActionError:
            raise
        except Exception as error:  # Provider adapters can raise service-specific errors.
            logger.info("Play Together transcription failed (%s)", type(error).__name__)
            raise ActionError("语音识别暂时没有接上，再说一次就好。", 503) from None
        text = (text or "").strip()[:4000]
        if not text:
            raise ActionError("刚才没有听清，可以再说一次。", 422)
        return text

    async def reply(self, request):
        digest, access = self.service.authenticate(request)
        standalone = standalone_mode(request)
        self.check_player(access, standalone)
        body = await request.json()
        identifier = body.get("id") if isinstance(body, dict) else None
        if not isinstance(identifier, str) or not any(item["id"] == identifier for item in access.receipts):
            raise ActionError("没有找到这条语音回复。", 404)
        history = self.plugin.dialogue(access.origin, access.player_id)
        message = next((item for item in reversed(history) if item.get("voice") and item["role"] == "ai"
                        and item.get("reply_to") == identifier and time.time() - item["time"] < 180), None)
        if message is None:
            raise ActionError("这条语音已过期，聊天里还留着文字。", 404)
        key = (access.scope, access.player_id)
        if key in self.speaking:
            raise ActionError("伙伴已经在准备语音回复。", 409)
        self.speaking.add(key)
        try:
            data, content_type = await self.synthesize(access.origin, message["text"][:1200])
        except ActionError:
            raise
        except Exception as error:  # Provider adapters can raise service-specific errors.
            logger.info("Play Together synthesis failed (%s)", type(error).__name__)
            raise ActionError("这次语音没有播出来，回复已显示在聊天里。", 503) from None
        finally:
            self.speaking.discard(key)
        if self.plugin.state.accesses.get(digest) is not access:
            raise ActionError("邀请已失效，请从原聊天重新进入。", 401)
        self.check_player(access, standalone)
        return self.service.http.Response(body=data, content_type=content_type)

    async def synthesize(self, origin, text):
        async with asyncio.timeout(20):
            provider = await self.provider(origin, "tts")
            if provider is None:
                raise ActionError("请先在插件设置选择语音合成模型。", 409)
            if isinstance(provider, DashScopeTTS):
                return await provider.synthesize(text, MAX_REPLY_SIZE)
            path = Path(await provider.get_audio(text))
            media_type = mimetypes.guess_type(path.name)[0] or ""
            content_type = media_type if media_type.startswith("audio/") else "application/octet-stream"
            data = await asyncio.to_thread(read_reply, path)
            return data, content_type


def read_reply(path):
    with path.open("rb") as audio:
        data = audio.read(MAX_REPLY_SIZE + 1)
    if not data or len(data) > MAX_REPLY_SIZE:
        raise ValueError("Invalid reply audio size")
    return data
