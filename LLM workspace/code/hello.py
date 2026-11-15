"""Smoke test: standard library only, no network."""
import json, platform, sys

print("python:", sys.version.split()[0], "on", platform.machine())
print("stdlib json works:", json.dumps({"sandboxed": True}))
