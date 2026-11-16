"""Wait for the private model server, then run one inference inside Docker."""

from __future__ import annotations

import os
import sys
import time
import urllib.error
import urllib.request

from aardvark_inference.__main__ import main


SERVER = "http://aardvark-model:8080/v1"


def wait_for_server(timeout: float = 120) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with opener.open(SERVER.removesuffix("/v1") + "/health", timeout=2) as response:
                if response.status == 200:
                    return
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(0.5)
    raise TimeoutError("private model server did not become ready")


if __name__ == "__main__":
    wait_for_server()
    os.environ["AARDVARK_CONTAINERIZED_LOCAL"] = "1"
    raise SystemExit(main(sys.argv[1:] + ["--backend", "local", "--base-url", SERVER]))
