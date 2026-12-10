"""Read the model catalog of an API already configured for generation."""

import asyncio
import json
from urllib.parse import urlsplit

import aiohttp


def set_model_options(field, selected, models, empty_label):
    options = {"": empty_label, **dict.fromkeys(models)}
    if isinstance(selected, str) and selected and selected not in options:
        options[selected] = f"{selected}（当前配置）"
    field.update(options=list(options), labels=[label or model for model, label in options.items()])


async def list_models(url, key):
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            return []
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        async with (
            aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as session,
            session.get(url, headers=headers, allow_redirects=False) as response,
        ):
            if response.status != 200:
                return []
            body = bytearray()
            async for chunk in response.content.iter_chunked(16384):
                body.extend(chunk)
                if len(body) > 512 * 1024:
                    return []
        payload = json.loads(body)
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list):
            return []
        return sorted({
            row["id"].strip()
            for row in data
            if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"].strip()
        })
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return []


async def configure_model_choices(config):
    schema = getattr(config, "schema", None)
    if not schema:
        return

    painting = config.get("painting") or {}
    image_base = str(painting.get("base_url") or "").strip().rstrip("/")
    novel_base = str(config.get("web_novel_api_base") or "").strip().rstrip("/")
    jobs = {}
    if painting.get("backend") == "OpenAI 兼容" and image_base:
        jobs["image"] = list_models(
            image_base.removesuffix("/images/generations") + "/models",
            str(painting.get("api_key") or "").strip(),
        )
    if novel_base:
        jobs["novel"] = list_models(
            novel_base.removesuffix("/chat/completions") + "/models",
            str(config.get("web_novel_api_key") or "").strip(),
        )
    catalogs = dict(zip(jobs, await asyncio.gather(*jobs.values())))
    image_models = catalogs.get("image") or ("gpt-image-2.5-sunburst", "gpt-image-2.5-flare", "gpt-image-1")
    set_model_options(schema["painting"]["items"]["model"], painting.get("model"), image_models, "请选择生图模型")
    set_model_options(schema["web_novel_model"], config.get("web_novel_model"), catalogs.get("novel", []), "请选择写作模型")
