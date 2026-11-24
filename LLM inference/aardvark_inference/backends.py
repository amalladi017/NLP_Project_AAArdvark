from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse


def mock_generate() -> dict:
    """Validate the pipeline without a GPU. NOT a real model prediction."""
    return {
        "raw_response": "a, b = map(int, input().split())\nprint(a + b)\n",
        "input_tokens": None,
        "output_tokens": None,
        "finish_reason": "mock",
    }


def local_chat_generate(
    *, system_prompt: str, user_prompt: str, model: str,
    base_url: str, max_tokens: int, temperature: float, timeout_seconds: float,
    seed: int | None,
) -> dict:
    parsed = urlparse(base_url)
    import os

    private_model = (parsed.hostname == "aardvark-model"
                     and os.getenv("AARDVARK_CONTAINERIZED_LOCAL") == "1"
                     and parsed.port == 8080)
    if parsed.scheme != "http" or (parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
                                   and not private_model):
        raise ValueError("Local inference requires loopback or the private Docker model server")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Invalid local server base URL")
    endpoint = base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "stream": False,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "reasoning_effort": "none",
    }
    if seed is not None:
        payload["seed"] = seed
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout_seconds) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Unable to reach local inference server: {exc}") from exc
    try:
        choice = body["choices"][0]
        content = choice["message"].get("content") or ""
        if not content.strip() and choice["message"].get("reasoning"):
            content = choice["message"]["reasoning"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Model returned empty or non-text content")
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError("Unexpected /v1/chat/completions response format") from exc
    usage = body.get("usage") or {}
    return {
        "raw_response": content,
        "input_tokens": usage.get("prompt_tokens"),
        "output_tokens": usage.get("completion_tokens"),
        "finish_reason": choice.get("finish_reason"),
    }


def gemini_chat_generate(
    *, system_prompt: str, user_prompt: str, model: str,
    max_tokens: int, temperature: float | None, timeout_seconds: float,
    seed: int | None,
) -> dict:
    """Send ONE coding problem to Gemini; no conversation history or tools."""
    import os

    from dotenv import find_dotenv, load_dotenv
    from google import genai
    from google.genai import types

    dotenv_file = find_dotenv(usecwd=True)
    if dotenv_file:
        load_dotenv(dotenv_file, override=False)

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY not found. Set it in the project-root .env "
            "or in your environment."
        )

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=int(timeout_seconds * 1000)),
    )
    if model == "gemini-3.8-flash" or temperature is None:
        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            max_output_tokens=max_tokens,
        )
    else:
        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            max_output_tokens=max_tokens,
            temperature=temperature,
            seed=seed,
        )

    try:
        response = client.models.generate_content(
            model=model,
            contents=user_prompt,
            config=config,
        )
    finally:
        client.close()

    content = response.text
    if not isinstance(content, str) or not content.strip():
        candidates = response.candidates or []
        finish = candidates[0].finish_reason if candidates else None
        usage = response.usage_metadata
        raise ValueError(
            "Gemini returned no text "
            f"(finish_reason={getattr(finish, 'name', finish)}, "
            f"output_tokens={usage.candidates_token_count if usage else None})."
        )

    usage = response.usage_metadata
    candidates = response.candidates or []
    finish_reason = candidates[0].finish_reason if candidates else None
    return {
        "raw_response": content,
        "input_tokens": usage.prompt_token_count if usage else None,
        "output_tokens": usage.candidates_token_count if usage else None,
        "finish_reason": getattr(finish_reason, "name", str(finish_reason) if finish_reason else None),
    }
