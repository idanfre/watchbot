"""Ask Google's Gemini a question and get JSON back (REST API, free tier).

Docs: https://ai.google.dev/gemini-api/docs/structured-output
The key goes in a header, never in the URL, so it can't end up in logs.
"""

import json
from typing import Any

import httpx

URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
TIMEOUT = 20


class GeminiError(RuntimeError):
    pass


async def ask_json(
    http: httpx.AsyncClient,
    api_key: str,
    model: str,
    system: str,
    text: str,
    schema: dict[str, Any],
) -> Any:
    """Send `text` with instructions `system`; return the answer, parsed, shaped like `schema`.

    Raises GeminiError for anything that isn't a complete JSON answer (network, quota, blocked).
    """
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": text}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseJsonSchema": schema,
            "thinkingConfig": {"thinkingLevel": "minimal"},  # a quick answer is enough here
            "maxOutputTokens": 2048,  # thinking counts too: room so the JSON isn't cut off
        },
    }
    try:
        resp = await http.post(
            URL.format(model=model),
            json=body,
            headers={"x-goog-api-key": api_key},
            timeout=TIMEOUT,
        )
    except httpx.HTTPError as exc:
        raise GeminiError(f"request failed: {type(exc).__name__}") from None
    if resp.status_code != 200:
        raise GeminiError(f"HTTP {resp.status_code}: {_error_message(resp)}")

    try:
        data = resp.json()
    except ValueError:
        raise GeminiError("response is not JSON") from None
    if reason := (data.get("promptFeedback") or {}).get("blockReason"):
        raise GeminiError(f"blocked: {reason}")
    candidate = (data.get("candidates") or [{}])[0]
    if (finish := candidate.get("finishReason")) != "STOP":
        raise GeminiError(f"stopped early: {finish}")
    parts = (candidate.get("content") or {}).get("parts") or []
    answer = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    try:
        return json.loads(answer)
    except ValueError:
        raise GeminiError(f"answer is not JSON: {answer[:200]}") from None


def _error_message(resp: httpx.Response) -> str:
    try:
        return str(resp.json()["error"]["message"])[:200]
    except (ValueError, KeyError, TypeError):
        return resp.text[:200]
