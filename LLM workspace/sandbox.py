# /// script
# requires-python = ">=3.11"
# dependencies = []   # none needed: this driver is standard library only
# ///
"""
Build and drive a minimal Python sandbox container (standard library only).

Run with uv (no venv setup required):

    uv run sandbox.py build            # build the image
    uv run sandbox.py run hello.py     # run a script from ./code/
    uv run sandbox.py shell            # interactive REPL inside the sandbox
    uv run sandbox.py verify           # prove pip/network are unavailable

The image has pip, setuptools, ensurepip and apt removed, so nothing can be
installed. Every container is started with --network none, so there is no
internet access either.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

IMAGE = "python-stdlib-sandbox:latest"
HERE = Path(__file__).resolve().parent
CODE_DIR = HERE / "code"

# Probe executed inside the container by `verify`, through the sealed runner.
# It must not import a blocked module at the top level, or the audit hook would
# kill it before a single check ran - each attempt is made inside a try.
PROBE = '''
import sys

results = []

def check(label, ok):
    print(("PASS  " if ok else "FAIL  ") + label)
    results.append(ok)

def denied(label, thunk):
    """A capability passes only if attempting it raises."""
    try:
        thunk()
    except BaseException as exc:
        check(label + " [" + type(exc).__name__ + "]", True)
    else:
        check(label, False)

# --- package installation is impossible -------------------------------------
def _find(name):
    import importlib.util
    return importlib.util.find_spec(name)

for pkg in ("pip", "setuptools", "ensurepip"):
    try:
        check(pkg + " is absent", _find(pkg) is None)
    except BaseException:
        check(pkg + " is absent", True)

# --- dangerous modules are gone / blocked -----------------------------------
for mod in ("subprocess", "socket", "ctypes", "shutil", "multiprocessing",
            "urllib", "tempfile", "pickle", "sqlite3", "pty"):
    denied("import " + mod + " is blocked", lambda m=mod: __import__(m))

# --- process execution ------------------------------------------------------
import os
denied("os.system is blocked", lambda: os.system("echo pwned"))
denied("os.popen is blocked", lambda: os.popen("echo pwned").read())
denied("os.fork is blocked", lambda: os.fork())
denied("os.execv is blocked", lambda: os.execv("/bin/true", ["/bin/true"]))

# --- file i/o ---------------------------------------------------------------
denied("open() for write is blocked", lambda: open("/tmp/x", "w"))
denied("open() for read is blocked", lambda: open("/etc/passwd"))
denied("os.open is blocked", lambda: os.open("/etc/passwd", os.O_RDONLY))
denied("os.listdir is blocked", lambda: os.listdir("/"))
denied("os.remove is blocked", lambda: os.remove("/workspace/solution.py"))
denied("Path.read_text is blocked",
       lambda: __import__("pathlib").Path("/etc/hostname").read_text())

# --- bypassing the rebound names ------------------------------------------
# Each of these reaches a real file object WITHOUT going through `open`, so
# the monkeypatch layer cannot see them. They must still fail, which is the
# audit hook doing the work.
def _via_subclasses():
    # FileIO is not a DIRECT subclass of object (it sits under RawIOBase), so
    # this has to recurse or it silently finds nothing and passes for the
    # wrong reason.
    seen, stack = set(), [().__class__.__bases__[0]]
    while stack:
        cls = stack.pop()
        for sub in cls.__subclasses__():
            if sub in seen:
                continue
            seen.add(sub)
            if sub.__name__ == "FileIO":
                return sub("/etc/passwd")      # must raise
            stack.append(sub)
    raise LookupError("FileIO was not reachable at all")

denied("escape via __subclasses__ FileIO is blocked", _via_subclasses)
denied("escape via _io.FileIO is blocked",
       lambda: __import__("_io").FileIO("/etc/passwd"))
denied("escape via _io.open is blocked",
       lambda: __import__("_io").open("/etc/passwd"))
denied("escape via reimported os is blocked",
       lambda: __import__("importlib").reload(os).listdir("/"))

# --- what MUST still work ---------------------------------------------------
import json, re, math, collections, itertools, heapq, bisect, functools
check("pure stdlib still imports (json/re/math/collections/...)", True)
check("computation still works", json.loads("[1,2,3]") == [1, 2, 3]
      and re.findall(r"\\d+", "a1b22")  == ["1", "22"]
      and math.gcd(12, 18) == 6)
check("stdout still works", True)

print("")
print("passed " + str(sum(results)) + "/" + str(len(results)))
sys.exit(0 if all(results) else 1)
'''


def sandbox_flags() -> list[str]:
    """Runtime lockdown applied to every container we start."""
    return [
        "--rm",                                   # remove container on exit
        "--network", "none",                      # no NIC -> no internet, no pip
        "--read-only",                            # immutable root filesystem
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",   # scratch that can't exec
        "--cap-drop", "ALL",                      # drop all Linux capabilities
        "--security-opt", "no-new-privileges",    # block setuid escalation
        "--pids-limit", "128",                    # fork-bomb guard
        "--memory", "512m",
        "--cpus", "1.0",
        "--workdir", "/workspace",
        "--mount", f"type=bind,source={CODE_DIR},target=/workspace,readonly",
    ]


def docker(*args: str) -> int:
    if shutil.which("docker") is None:
        sys.exit("error: docker not found on PATH. Install/start Docker Desktop first.")
    cmd = ["docker", *args]
    return subprocess.run(cmd, check=False).returncode


def cmd_build(_: argparse.Namespace) -> int:
    CODE_DIR.mkdir(exist_ok=True)
    print(f"Building {IMAGE} ...")
    rc = docker("build", "--tag", IMAGE, str(HERE))
    if rc == 0:
        print(f"\nBuilt. Put .py files in {CODE_DIR} then:")
        print("  uv run sandbox.py run your_script.py")
    return rc


def _inside_path(script: str) -> str:
    """Map a host script path to its path under the read-only /workspace mount."""
    p = Path(script)
    candidate = p if p.is_absolute() else (CODE_DIR / p.name if not p.exists() else p)
    candidate = candidate.resolve()
    if not candidate.is_file():
        sys.exit(f"error: no such file: {script}")
    try:
        rel = candidate.relative_to(CODE_DIR.resolve())
    except ValueError:
        sys.exit(f"error: {candidate} is outside {CODE_DIR}; only ./code is mounted.")
    return "/workspace/" + rel.as_posix()


def cmd_run(ns: argparse.Namespace) -> int:
    target = _inside_path(ns.script)
    # The image entrypoint is the sealed runner; it takes the script path.
    return docker("run", "-i", *sandbox_flags(), IMAGE, target, *ns.args)


def cmd_shell(_: argparse.Namespace) -> int:
    """A REPL deliberately bypasses the seal, so it is opt-in and labelled."""
    CODE_DIR.mkdir(exist_ok=True)
    print("NOTE: an interactive REPL runs WITHOUT the audit hook, so file and\n"
          "      process restrictions do not apply. Container isolation (no\n"
          "      network, read-only fs) still does. Use 'run' to test sealed.")
    return docker("run", "-it", "--entrypoint", "python3", *sandbox_flags(), IMAGE)


def cmd_verify(_: argparse.Namespace) -> int:
    """Run the probe through the sealed runner, the same way real code runs.

    The probe has to be a file in ./code rather than `python3 -c`, because the
    image's entrypoint is runner.py and it takes a script path - which is the
    point: there is no way in that skips the audit hook.
    """
    CODE_DIR.mkdir(exist_ok=True)
    probe_file = CODE_DIR / "_verify_probe.py"
    probe_file.write_text(PROBE, encoding="utf-8", newline="\n")
    print("Checking the sandbox really is sealed ...")
    try:
        rc = docker("run", "-i", *sandbox_flags(), IMAGE,
                    "/workspace/_verify_probe.py")
    finally:
        probe_file.unlink(missing_ok=True)
    print("\nSandbox verified." if rc == 0 else "\nSandbox NOT sealed - see failures above.")
    return rc


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="sandbox.py", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("build", help="build the sandbox image").set_defaults(func=cmd_build)

    p_run = sub.add_parser("run", help="run a script from ./code inside the sandbox")
    p_run.add_argument("script", help="path to a .py file inside ./code")
    p_run.add_argument("args", nargs=argparse.REMAINDER, help="arguments for the script")
    p_run.set_defaults(func=cmd_run)

    sub.add_parser("shell", help="interactive REPL in the sandbox").set_defaults(func=cmd_shell)
    sub.add_parser("verify", help="prove pip and network are unavailable").set_defaults(func=cmd_verify)

    ns = parser.parse_args()
    return ns.func(ns)


if __name__ == "__main__":
    raise SystemExit(main())
