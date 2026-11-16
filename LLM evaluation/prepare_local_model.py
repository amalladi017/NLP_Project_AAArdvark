"""Download a configured, checksum-pinned GGUF for local Docker tests."""

from __future__ import annotations

import argparse
import hashlib
import json
import urllib.request
from pathlib import Path


HERE = Path(__file__).resolve().parent


def checksum(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="smollm_smoke")
    args = parser.parse_args()
    models = json.loads((HERE / "models.json").read_text(encoding="utf-8"))["models"]
    if args.model not in models:
        parser.error(f"unknown model alias: {args.model}")
    model = models[args.model]
    if model["backend"] != "local-docker" or not model.get("source_url"):
        parser.error("model must be a downloadable local-docker configuration")
    target = (HERE / model["model_file"]).resolve()
    if not target.is_relative_to(HERE / "models-cache"):
        parser.error("model file must be inside models-cache")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and checksum(target) == model["sha256"]:
        print(f"Already verified: {target}")
        return
    temporary = target.with_suffix(".download")
    try:
        with urllib.request.urlopen(model["source_url"], timeout=180) as response, temporary.open("wb") as output:
            while block := response.read(1024 * 1024):
                output.write(block)
        if checksum(temporary) != model["sha256"]:
            raise ValueError("downloaded checkpoint SHA-256 mismatch")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"Verified: {target}")


if __name__ == "__main__":
    main()
