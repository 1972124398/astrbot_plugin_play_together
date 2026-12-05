"""Alibaba Cloud Model Studio speech calls with per-client credentials."""

import asyncio
import base64
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory

import aiohttp
import dashscope

from .framework import ActionError

REQUEST_TIMEOUT = 15


@dataclass(frozen=True)
class DashScopeConnection:
    api_key: str = field(repr=False)
    region: str
    workspace: str

    @classmethod
    def from_config(cls, config, provider_key=""):
        api_key = str(config.get("web_dashscope_api_key") or "").strip()
        api_key = api_key or str(provider_key or "").strip() or os.getenv("DASHSCOPE_API_KEY", "").strip()
        if not api_key:
            raise ActionError("请为小屋设置百炼 API Key，或选择已有密钥的 DashScope TTS。", 409)
        region = str(config.get("web_dashscope_region") or "cn-beijing").strip()
        workspace = str(config.get("web_dashscope_workspace") or "").strip()
        if region not in {"cn-beijing", "ap-southeast-1"} or (workspace and not re.fullmatch(r"[a-z0-9-]{1,64}", workspace)):
            raise ActionError("请检查百炼的地域和业务空间 ID。", 409)
        return cls(api_key, region, workspace)

    def client_options(self):
        return {"api_key": self.api_key, "region": self.region, "workspace": self.workspace or None,
                "timeout": REQUEST_TIMEOUT, "max_retries": 0}


@dataclass(frozen=True)
class DashScopeASR:
    connection: DashScopeConnection
    model: str

    async def transcribe(self, audio, sample_rate):
        return await asyncio.to_thread(self.recognize, audio, sample_rate)

    def recognize(self, audio, sample_rate):
        with TemporaryDirectory(prefix="play-together-asr-") as folder, dashscope.Client(**self.connection.client_options()) as client:
            path = Path(folder) / "speech.wav"
            path.write_bytes(audio)
            sentences = []
            for event in client.audio.asr.recognize_file(
                str(path), model=self.model, format="wav", sample_rate=sample_rate,
            ):
                payload = event.get("payload") or {}
                sentence = (payload.get("output") or {}).get("sentence") or {}
                if (sentence.get("text") and not sentence.get("heartbeat")
                        and (sentence.get("sentence_end") or sentence.get("end_time") is not None)):
                    sentences.append(sentence["text"])
            return " ".join(sentences)


@dataclass(frozen=True)
class DashScopeTTS:
    connection: DashScopeConnection
    model: str
    voice: str

    async def synthesize(self, text, limit):
        if self.model.startswith("cosyvoice-"):
            audio = await asyncio.to_thread(self.cosyvoice, text)
            content_type = "audio/mpeg"
        else:
            async with dashscope.AsyncClient(**self.connection.client_options()) as client:
                reply = await client.audio.tts.http.synthesize(text, model=self.model, voice=self.voice)
            encoded = (reply.output.get("audio") or {}).get("data")
            if encoded:
                audio = base64.b64decode(encoded, validate=True)
            elif reply.audio_url:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)) as session:
                    async with session.get(reply.audio_url) as response:
                        response.raise_for_status()
                        audio = bytearray()
                        async for chunk in response.content.iter_chunked(65536):
                            audio.extend(chunk)
                            if len(audio) > limit:
                                raise ValueError("Audio reply is too large")
                        audio = bytes(audio)
            else:
                raise ValueError("Missing DashScope audio")
            content_type = "audio/wav" if audio.startswith(b"RIFF") else "audio/mpeg"
        if not audio or len(audio) > limit:
            raise ValueError("Invalid DashScope audio size")
        return audio, content_type

    def cosyvoice(self, text):
        with dashscope.Client(**self.connection.client_options()) as client:
            return client.audio.tts.synthesize(text, model=self.model, voice=self.voice, format="mp3", sample_rate=24000)
