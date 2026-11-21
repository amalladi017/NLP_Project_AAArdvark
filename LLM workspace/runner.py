"""
Sealed runner - the only entry point for untrusted code in the sandbox.

Lives at /opt/runner.py inside the image, OUTSIDE the read-only /workspace
mount, so the submitted solution cannot modify it.

Two things cannot be deleted from a working Python: the `open` builtin (it is
implemented in C) and the `os`/`io` modules (the interpreter imports them at
startup, and `io` *is* stdin/stdout). So instead of deleting them we revoke
their dangerous capabilities with a PEP 578 audit hook.

An audit hook is the right tool because:
  - it fires inside CPython, below the Python API, so it catches a call no
    matter which module wrapper reaches it
  - once installed it CANNOT be removed or replaced - there is no
    sys.removeaudithook - so untrusted code cannot undo it

What stays allowed: reading stdin, writing stdout/stderr, importing stdlib
modules, and pure computation. Everything else below is denied.
"""

from __future__ import annotations

import sys

STDLIB_PREFIXES = (
    "/usr/local/lib/python3.12",
    "/usr/local/lib/python312.zip",
)

# Modules that must never be importable, even if a copy survives in the image.
BLOCKED_IMPORTS = frozenset({
    "subprocess", "socket", "ssl", "ctypes", "multiprocessing", "shutil",
    "tempfile", "pty", "tty", "fcntl", "termios", "mmap", "selectors",
    "asyncio", "socketserver", "http", "urllib", "ftplib", "smtplib",
    "poplib", "imaplib", "telnetlib", "xmlrpc", "webbrowser", "sqlite3",
    "dbm", "shelve", "pickle", "pdb", "bdb", "venv", "ensurepip",
    "runpy", "pipes", "nis", "crypt", "curses", "resource",
    "pwd", "grp", "spwd", "syslog", "_socket", "_ssl", "_ctypes",
    "_multiprocessing", "_posixsubprocess", "_sqlite3",
})

# Audit events that are always refused. These are the names CPython raises;
# blocking the event catches every wrapper that funnels into it, so e.g.
# denying "os.exec" stops os.execv, os.execvp, os.execve and so on.
BLOCKED_EVENTS = frozenset({
    # process execution / "console commands"
    "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork",
    "os.forkpty", "os.fork_exec", "subprocess.Popen", "pty.spawn",
    "os.kill", "os.killpg",
    # networking
    "socket.socket", "socket.bind", "socket.connect", "socket.getaddrinfo",
    "socket.gethostbyname", "socket.gethostbyaddr", "socket.sethostname",
    # arbitrary memory / native code: would let code bypass this very hook
    "ctypes.dlopen", "ctypes.dlsym", "ctypes.dlsym/handle",
    "ctypes.call_function", "ctypes.get_errno", "ctypes.set_errno",
    # filesystem mutation
    "os.remove", "os.rename", "os.link", "os.symlink", "os.mkdir",
    "os.rmdir", "os.chmod", "os.chown", "os.lchown", "os.fchmod",
    "os.fchown", "os.truncate", "os.utime", "os.rmtree", "os.replace",
    "shutil.copyfile", "shutil.copymode", "shutil.copystat",
    "shutil.move", "shutil.rmtree", "shutil.unpack_archive",
    "tempfile.mkstemp", "tempfile.mkdtemp",
    # filesystem inspection. NOTE: os.listdir and os.scandir are NOT here -
    # Python's import system calls listdir on a package directory to find its
    # submodules, so denying them outright breaks `import json`. They are
    # path-scoped in _audit() instead: stdlib allowed, everywhere else denied.
    "os.walk", "glob.glob", "glob.glob/2",
    "os.chdir", "os.fchdir", "os.getxattr", "os.setxattr", "os.listxattr",
    # environment and interpreter tampering. NOTE: the "exec" event is not
    # blocked - this runner itself exec()s the solution, and the hook is
    # already installed by then.
    "os.putenv", "os.unsetenv", "cpython.run_module",
    # misc escape routes
    "pickle.find_class", "mmap.__new__", "msvcrt.open_osfhandle",
    "ftplib.connect", "smtplib.connect", "urllib.Request",
    "http.client.connect", "webbrowser.open",
})

WRITE_MODE_CHARS = frozenset("wxa+")


class SandboxViolation(PermissionError):
    """Raised when sealed code attempts a revoked capability."""


def _is_stdlib(path: object) -> bool:
    if isinstance(path, bytes):
        try:
            path = path.decode("utf-8", "replace")
        except Exception:
            return False
    if not isinstance(path, str):
        return False
    return path.startswith(STDLIB_PREFIXES)


def _audit(event: str, args: tuple) -> None:
    if event in BLOCKED_EVENTS:
        raise SandboxViolation(
            "sandbox: '" + event + "' is disabled. This sandbox allows only "
            "computation plus stdin/stdout; no files, processes or network."
        )

    if event == "import":
        name = args[0] if args else ""
        root = str(name).split(".")[0]
        if root in BLOCKED_IMPORTS or str(name) in BLOCKED_IMPORTS:
            raise SandboxViolation(
                "sandbox: importing '" + str(name) + "' is disabled. Use only "
                "pure-computation standard library modules."
            )
        return

    if event == "open":
        # args = (path, mode, flags); mode is None for the os.open path.
        path = args[0] if args else None
        mode = args[1] if len(args) > 1 else None
        writing = isinstance(mode, str) and bool(WRITE_MODE_CHARS & set(mode))
        # Importing a stdlib module opens its .py/.pyc, so stdlib reads must
        # stay allowed or nothing could import at all. Everything else - and
        # every write, stdlib included - is refused.
        if not writing and _is_stdlib(path):
            return
        raise SandboxViolation(
            "sandbox: file access is disabled (attempted to open "
            + repr(path) + "). Read your input from stdin and write your "
            "answer to stdout."
        )

    if event in ("os.listdir", "os.scandir"):
        # Path-scoped rather than denied outright: the import system lists a
        # package's directory to discover its submodules, so blocking stdlib
        # listings breaks `import json`. Listing anything else is refused.
        path = args[0] if args else None
        if _is_stdlib(path):
            return
        raise SandboxViolation(
            "sandbox: directory listing is disabled (attempted to list "
            + repr(path) + ")."
        )


# Attribute-level revocation: rebind the dangerous entry points to stubs that
# refuse. (module, attribute) pairs; a missing module or attribute is skipped,
# since layer 2 may already have deleted it.
#
# This is defence in depth, NOT the enforcement boundary. Rebinding a name
# does not destroy the object behind it, and Python keeps the originals
# reachable - e.g. walking ().__class__ to _io.FileIO reaches a file object
# without ever touching `open`. The audit hook is what stops that; this layer
# exists because it fails fast with a clear message, which keeps a model from
# burning turns rediscovering the rules.
REVOKED_ATTRS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("builtins", ("open",)),
    # NOTE: `io.open_code` and the private `_io` module are deliberately left
    # alone - CPython's import machinery calls them to load stdlib modules, so
    # patching them would break `import` itself.
    ("io", ("open", "FileIO")),
    ("os", (
        # file i/o
        "open", "fdopen", "remove", "unlink", "rename", "replace", "truncate",
        "mkdir", "makedirs", "rmdir", "removedirs", "link", "symlink",
        "readlink", "chmod", "chown", "lchown", "utime", "mkfifo", "mknod",
        # directory inspection
        "listdir", "scandir", "walk", "chdir", "fchdir", "getcwd_b",
        # process execution / console commands
        "system", "popen", "fork", "forkpty", "kill", "killpg", "abort",
        "execv", "execve", "execvp", "execvpe", "execl", "execle", "execlp",
        "spawnv", "spawnve", "spawnvp", "spawnl", "spawnle", "posix_spawn",
        "posix_spawnp", "pipe", "dup", "dup2", "putenv", "unsetenv",
    )),
    ("pathlib", ()),        # handled below: Path methods, not module attrs
)

REVOKED_PATH_METHODS = (
    "open", "read_text", "read_bytes", "write_text", "write_bytes",
    "unlink", "rmdir", "mkdir", "touch", "rename", "replace", "chmod",
    "iterdir", "glob", "rglob", "symlink_to", "hardlink_to", "expanduser",
)


def _make_stub(label: str):
    def _refuse(*_args, **_kwargs):
        raise SandboxViolation(
            "sandbox: " + label + " is disabled. This sandbox allows only "
            "computation plus stdin/stdout; no files, processes or network."
        )
    _refuse.__name__ = label.rsplit(".", 1)[-1]
    return _refuse


def _revoke_attributes() -> int:
    """Rebind dangerous callables to refusing stubs. Returns how many stuck."""
    revoked = 0
    for module_name, attrs in REVOKED_ATTRS:
        module = sys.modules.get(module_name)
        if module is None:
            try:
                module = __import__(module_name)
            except ImportError:
                continue
        for attr in attrs:
            if not hasattr(module, attr):
                continue            # already deleted by layer 2
            try:
                setattr(module, attr, _make_stub(module_name + "." + attr))
                revoked += 1
            except (AttributeError, TypeError):
                pass                # immutable builtin: the hook still covers it

    path_cls = getattr(sys.modules.get("pathlib"), "Path", None)
    if path_cls is not None:
        for attr in REVOKED_PATH_METHODS:
            if not hasattr(path_cls, attr):
                continue
            try:
                setattr(path_cls, attr, _make_stub("pathlib.Path." + attr))
                revoked += 1
            except (AttributeError, TypeError):
                pass
    return revoked


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("runner: expected a script path", file=sys.stderr)
        return 2
    target = argv[1]

    # Read and compile the solution BEFORE sealing, because afterwards this
    # process may not open files either.
    try:
        with open(target, "r", encoding="utf-8") as stream:
            source = stream.read()
    except OSError as exc:
        print("runner: cannot read " + target + ": " + str(exc), file=sys.stderr)
        return 2
    import linecache, traceback
    try:
        code = compile(source, target, "exec")
    except SyntaxError as exc:
        # Same text Python itself prints: File "...", line N, the code, a caret.
        sys.stderr.write("".join(traceback.format_exception_only(type(exc), exc)))
        return 1

    # Hand the source to linecache so tracebacks can show the offending line.
    # linecache normally re-reads the file, which the sandbox will forbid.
    # An mtime of None means "never re-check this entry".
    linecache.cache[target] = (len(source), None, source.splitlines(True), target)

    # Pre-import what the interpreter needs for a clean shutdown, plus the
    # modules solutions commonly use. Doing it before the seal warms the
    # import caches, so the hook's stdlib allowance is a fallback rather than
    # something every import depends on.
    import codecs, encodings.utf_8  # noqa: F401
    for name in ("json", "re", "math", "collections", "itertools", "functools",
                 "heapq", "bisect", "string", "decimal", "fractions", "array",
                 "datetime", "copy", "random", "textwrap", "unicodedata"):
        try:
            __import__(name)
        except ImportError:
            pass

    # Format a throwaway exception now. The traceback module imports helpers
    # lazily on first use (e.g. _colorize on newer Pythons), and after the seal
    # those imports would be denied and the real traceback would be lost.
    try:
        raise ValueError("warm-up")
    except ValueError as warm:
        traceback.format_exception(type(warm), warm, warm.__traceback__)

    sys.argv = [target]

    # Seal in this order, and only now:
    #   1. revoke the attributes - must happen after the pre-imports above,
    #      or those imports would hit their own stubs
    #   2. install the audit hook - the point of no return, and the layer that
    #      actually enforces, since step 1 is bypassable
    _revoke_attributes()
    sys.addaudithook(_audit)

    namespace = {"__name__": "__main__", "__file__": target, "__builtins__": __builtins__}
    try:
        exec(code, namespace)
    except SandboxViolation as exc:
        print("SandboxViolation: " + str(exc), file=sys.stderr)
        return 1
    except SystemExit as exc:
        return int(exc.code or 0)
    except BaseException as exc:
        # Full Python traceback. Source lines come from the linecache entry
        # primed above, so nothing needs to read a file. tb_next skips this
        # runner's own exec() frame so the trace starts at the solution.
        try:
            tb = exc.__traceback__.tb_next or exc.__traceback__
            sys.stderr.write("".join(traceback.format_exception(type(exc), exc, tb)))
        except BaseException:
            print(type(exc).__name__ + ": " + str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
