"""Optional OpenAI-compatible LLM / Vision-LLM client with silent graceful degradation."""
import http.client
import json
import os
import re
import urllib.error
import urllib.request
from typing import Any

from flask import current_app, has_app_context

DEFAULT_BASE_URL = "https://open.bigmodel.cn/api/paas/v4"
DEFAULT_MODEL = "glm-4-flash"
DEFAULT_VISION_MODEL = "glm-4v-flash"
DEFAULT_TIMEOUT = 12.0
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


def _config_str(key: str, default: str) -> str:
    raw: Any = None
    if has_app_context() and key in current_app.config and current_app.config[key] is not None:
        raw = current_app.config[key]
    else:
        raw = os.environ.get(key, default)
    return str(raw).strip()


def _config_float(key: str, default: float) -> float:
    raw: Any = None
    if has_app_context() and key in current_app.config and current_app.config[key] is not None:
        raw = current_app.config[key]
    else:
        raw = os.environ.get(key, default)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def llm_configured() -> bool:
    """Return True iff an API key is configured for external LLM calls."""
    return bool(_config_str("LLM_API_KEY", ""))


def _extract_message_text(content: Any) -> str | None:
    if isinstance(content, str):
        cleaned = content.strip()
        return cleaned or None
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        cleaned = "\n".join(parts).strip()
        return cleaned or None
    return None


def _log_failure(reason: str) -> None:
    if has_app_context():
        current_app.logger.warning("llm_request_fallback reason=%s", reason)


def chat_text(
    system_prompt: str,
    user_prompt: str,
    *,
    image_data_uri: str | None = None,
    model: str | None = None,
) -> tuple[str | None, str]:
    """Call an OpenAI-compatible chat completions endpoint; never raises."""
    api_key = _config_str("LLM_API_KEY", "")
    if not api_key:
        return None, "unconfigured"

    base_url = _config_str("LLM_BASE_URL", DEFAULT_BASE_URL)
    if not base_url.startswith(("https://", "http://")):
        _log_failure("invalid_base_url")
        return None, "invalid_base_url"

    selected_model = (
        model.strip()
        if isinstance(model, str) and model.strip()
        else _config_str(
            "LLM_VISION_MODEL" if image_data_uri else "LLM_MODEL",
            DEFAULT_VISION_MODEL if image_data_uri else DEFAULT_MODEL,
        )
    )
    timeout = _config_float("LLM_TIMEOUT", DEFAULT_TIMEOUT)

    user_content: Any
    if image_data_uri:
        user_content = [
            {"type": "text", "text": user_prompt},
            {"type": "image_url", "image_url": {"url": image_data_uri}},
        ]
    else:
        user_content = user_prompt

    payload: dict[str, Any] = {
        "model": selected_model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        "temperature": 0.3,
    }
    url = f"{base_url.rstrip('/')}/chat/completions"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_bytes = resp.read(MAX_RESPONSE_BYTES)
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        reason = f"http_{exc.code}"
        _log_failure(reason)
        return None, reason
    except urllib.error.URLError:
        _log_failure("network_error")
        return None, "network_error"
    except TimeoutError:
        _log_failure("timeout")
        return None, "timeout"
    except (OSError, ValueError, UnicodeError, http.client.HTTPException):
        _log_failure("decode_error")
        return None, "decode_error"
    except (RuntimeError, LookupError, TypeError, AttributeError):
        _log_failure("unexpected_error")
        return None, "unexpected_error"

    if not isinstance(parsed, dict):
        _log_failure("invalid_payload")
        return None, "invalid_payload"
    choices = parsed.get("choices")
    if not isinstance(choices, list) or not choices:
        _log_failure("empty_choices")
        return None, "empty_choices"
    first = choices[0]
    if not isinstance(first, dict):
        _log_failure("invalid_choice")
        return None, "invalid_choice"
    message = first.get("message")
    if not isinstance(message, dict):
        _log_failure("invalid_message")
        return None, "invalid_message"
    content = _extract_message_text(message.get("content"))
    if content is None:
        _log_failure("empty_content")
        return None, "empty_content"
    return content, "llm"


def _extract_json_object(raw: str) -> dict[str, Any] | None:
    stripped = raw.strip()
    if not stripped:
        return None
    candidates: list[str] = [stripped]
    for block in FENCE_RE.findall(stripped):
        block_clean = block.strip()
        if block_clean:
            candidates.append(block_clean)

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed

    start = stripped.find("{")
    end = stripped.rfind("}")
    if 0 <= start < end:
        try:
            parsed = json.loads(stripped[start : end + 1])
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            return parsed

    decoder = json.JSONDecoder()
    idx = 0
    while idx < len(stripped):
        brace = stripped.find("{", idx)
        if brace < 0:
            break
        try:
            obj, _ = decoder.raw_decode(stripped, brace)
        except ValueError:
            idx = brace + 1
            continue
        if isinstance(obj, dict):
            return obj
        idx = brace + 1
    return None


def chat_json(
    system_prompt: str,
    user_prompt: str,
    *,
    image_data_uri: str | None = None,
    model: str | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Call the LLM and parse a JSON object (including ```json fenced blocks)."""
    content, reason = chat_text(
        system_prompt,
        user_prompt,
        image_data_uri=image_data_uri,
        model=model,
    )
    if content is None:
        return None, reason
    parsed = _extract_json_object(content)
    if parsed is None:
        _log_failure("invalid_json")
        return None, "invalid_json"
    return parsed, "llm"
