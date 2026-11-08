# Minimal Python sandbox: pure computation plus stdin/stdout, nothing else.
#
# Four layers, because no single one is sufficient:
#   1. no package manager  -> nothing can be installed  (this file)
#   2. dangerous stdlib modules physically deleted       (this file)
#   3. monkeypatching rebinds the entry points           (runner.py)
#   4. an audit hook catches what step 3 cannot          (runner.py)
#
# Layers 3 and 4 are needed because `open`, `os` and `io` cannot be removed
# from a working Python: open is a C builtin, io *is* stdin/stdout, and the
# interpreter imports os during startup. See runner.py.
FROM python:3.12-slim

ENV PYLIB=/usr/local/lib/python3.12

# ---------------------------------------------------------------------------
# Layer 1: remove every package-installation mechanism.
# ---------------------------------------------------------------------------
RUN python -m pip uninstall -y pip setuptools wheel 2>/dev/null || true \
 && rm -rf "$PYLIB/ensurepip" \
 && rm -rf "$PYLIB/site-packages"/* \
 && rm -f /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.12 \
          /usr/local/bin/easy_install* /usr/local/bin/wheel \
 && rm -rf /root/.cache \
 && rm -f /usr/bin/apt /usr/bin/apt-get /usr/bin/apt-cache /usr/bin/dpkg \
 && rm -rf /var/lib/apt/lists/*

# ---------------------------------------------------------------------------
# Layer 2: delete the stdlib modules that grant process, network or
# filesystem-tree access. Everything here is removable without breaking
# interpreter startup; os.py, io.py, pathlib and the like must stay, and are
# handled by layers 3 and 4 instead.
# ---------------------------------------------------------------------------
RUN cd "$PYLIB" \
    # process execution and "console commands"
 && rm -f subprocess.py pty.py tty.py pipes.py sched.py \
    # networking
 && rm -f socket.py ssl.py socketserver.py ftplib.py smtplib.py poplib.py \
          imaplib.py telnetlib.py nntplib.py selectors.py uuid.py \
 && rm -rf http urllib xmlrpc asyncio wsgiref email \
    # native code loading: ctypes could call syscalls directly and walk
    # straight past the audit hook, so it has to go entirely
 && rm -rf ctypes \
    # process spawning / shared state
 && rm -rf multiprocessing concurrent \
    # filesystem tree manipulation
 && rm -f shutil.py tempfile.py filecmp.py fileinput.py glob.py \
          mailbox.py netrc.py \
    # on-disk databases and object deserialisation
 && rm -rf sqlite3 dbm \
    # copyreg.py deliberately stays: re/__init__.py imports it, so removing
    # it would break regular expressions.
 && rm -f shelve.py pickle.py pickletools.py \
    # debuggers (pdb can open a shell), packaging, GUI, misc
 && rm -f pdb.py bdb.py cProfile.py profile.py pstats.py trace.py \
          webbrowser.py antigravity.py this.py crypt.py nis.py \
 && rm -rf venv idlelib tkinter turtledemo lib2to3 curses \
 && rm -f turtle.py \
    # the matching C extension modules
 && rm -f lib-dynload/_socket*.so lib-dynload/_ssl*.so \
          lib-dynload/_ctypes*.so lib-dynload/_sqlite3*.so \
          lib-dynload/_multiprocessing*.so lib-dynload/_posixshmem*.so \
          lib-dynload/_posixsubprocess*.so lib-dynload/_curses*.so \
          lib-dynload/_dbm*.so lib-dynload/_gdbm*.so \
          lib-dynload/readline*.so lib-dynload/_pickle*.so \
          lib-dynload/mmap*.so lib-dynload/termios*.so lib-dynload/nis*.so \
    # drop cached bytecode so the deleted modules cannot load from __pycache__
 && find "$PYLIB" -name '__pycache__' -type d -prune -exec rm -rf {} +

# ---------------------------------------------------------------------------
# Layers 3 and 4: the sealed runner (monkeypatching + audit hook). Kept at
# /opt, outside the /workspace mount, so submitted code cannot read or
# replace it.
# ---------------------------------------------------------------------------
COPY runner.py /opt/runner.py

# The last layer that needs a shell: create the user, then delete the shells
# themselves, so there is nothing left to exec even if a spawn slipped past the
# audit hook. /usr/bin/timeout stays - the host uses it to cap runtime.
RUN useradd --create-home --shell /usr/sbin/nologin sandbox \
 && chmod 0444 /opt/runner.py \
 && rm -f /bin/sh /bin/bash /bin/dash /usr/bin/env
USER sandbox
WORKDIR /workspace

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONNOUSERSITE=1 \
    PYTHONHASHSEED=0

# Untrusted code is always launched through the runner, never directly.
ENTRYPOINT ["python3", "/opt/runner.py"]
CMD ["/workspace/solution.py"]
