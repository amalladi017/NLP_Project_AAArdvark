"""A fake LLM server: answers every prompt with random words. NOT a real model.

It speaks just enough of the OpenAI-style API that llama.cpp's server does
(`GET /health`, `POST /v1/chat/completions`) for the inference worker to use it
unchanged. Replies are seeded from the request seed plus the prompt, so the same
question and seed give the same text, which keeps pipeline runs repeatable.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import string
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def random_reply(seed: int, prompt: str, max_tokens: int) -> str:
    digest = hashlib.sha256(f"{seed}\0{prompt}".encode("utf-8")).digest()
    rng = random.Random(digest)
    words = rng.randint(8, max(8, min(max_tokens, 120)))
    return " ".join("".join(rng.choices(string.ascii_lowercase, k=rng.randint(2, 9)))
                    for _ in range(words))


class Handler(BaseHTTPRequestHandler):
    default_seed = 0

    def _send(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802 (http.server naming)
        self._send(200 if self.path == "/health" else 404, {"status": "ok"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/v1/chat/completions":
            return self._send(404, {"error": "not found"})
        length = int(self.headers.get("Content-Length", 0))
        request = json.loads(self.rfile.read(length) or b"{}")
        prompt = "\n".join(m.get("content", "") for m in request.get("messages", []))
        max_tokens = int(request.get("max_tokens") or 64)
        text = random_reply(int(request.get("seed", self.default_seed)), prompt, max_tokens)
        completion = len(text.split())
        self._send(200, {
            "model": request.get("model", "mock-random-strings"),
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": len(prompt.split()), "completion_tokens": completion,
                      "total_tokens": len(prompt.split()) + completion},
        })

    def log_message(self, *args) -> None:  # keep container logs quiet
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    Handler.default_seed = args.seed
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
