"""A program in a real terminal, for tests that assert what a person sees (#1646).

The full-screen chat draws with curses. A stand-in screen checks what it asks
curses to draw; a terminal checks what arrives: scrolling regions, the alternate
screen, bracketed paste, key timing and resizes. This helper runs one command in
a private tmux server (its own socket, no user configuration, a fixed size) and
reads the screen back with ``capture-pane``. Waits poll the screen for a
condition; nothing sleeps a fixed time.
"""

from __future__ import annotations

import atexit
import contextlib
import fcntl
import functools
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import weakref
from pathlib import Path

POLL_SECONDS = 0.1
EXIT_DRAIN_SECONDS = 0.5
COMMAND_TIMEOUT = 15.0
# How long a wait gives the screen by default. A wait returns as soon as its condition holds, so
# this bound costs time only when a test fails. A full-screen chat test waits through several CLI
# processes and fixture stages at once (about 20 s idle from a reply to "Approve this plan?"), and a
# CI shard that runs four modules at a time can take twice as long as usual: 60 s failed there
# three times in a row on PR #4167 while the same wait took 18-25 s on an idle host.
WAIT_SECONDS = 180.0
# Runs the program as the terminal's foreground job, records its exit status and keeps
# the terminal open while the owning test process holds ``owner.lock``. A pane whose
# program has exited is no good to read if the server closes right away: tmux (3.6a)
# drops the first line the program printed, which is where a closing message lands.
# Watching ``owner.lock`` ensures that if the test runner dies (even via SIGKILL), the
# held child, private tmux server and socket directory are torn down immediately.
HOLD = """\
import contextlib, fcntl, os, shutil, signal, subprocess, sys, threading
signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C is for the program, not for this holder
status_path, lock_path, tmux_bin, socket_path = sys.argv[1:5]
child = subprocess.Popen(sys.argv[5:], preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))

def watch_owner():
    with contextlib.suppress(OSError):
        with open(lock_path, "rb") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
    if child.poll() is None:
        with contextlib.suppress(OSError):
            child.terminate()
        try:
            child.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                child.kill()
    with contextlib.suppress(OSError):
        subprocess.Popen(
            ["/bin/sh", "-c", '"$1" -S "$2" kill-server >/dev/null 2>&1; rm -rf "$3"', "sh", tmux_bin, socket_path, os.path.dirname(socket_path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    os._exit(0)

watcher = threading.Thread(target=watch_owner, daemon=True)
watcher.start()
code = child.wait()
with open(status_path, "w", encoding="utf-8") as status:
    status.write(str(code))
watcher.join()
"""
CONFIG = "set -g status off\nset -g history-limit 2000\nset -g escape-time 0\n"
_ACTIVE: weakref.WeakSet[TerminalScreen] = weakref.WeakSet()
_SIGNALS_INSTALLED = False


def _socket_dir() -> tempfile.TemporaryDirectory[str]:
    # macOS caps AF_UNIX paths at 104 bytes; stage TMPDIRs under .autocode/tool-containment-*/scratch exceed it.
    short = "/tmp" if os.path.isdir("/tmp") and os.access("/tmp", os.W_OK | os.X_OK) else None
    return tempfile.TemporaryDirectory(prefix="screen-", dir=short)


def _close_active() -> None:
    for screen in list(_ACTIVE):
        with contextlib.suppress(Exception):
            screen.close()


atexit.register(_close_active)


def _install_signal_cleanup() -> None:
    global _SIGNALS_INSTALLED
    if _SIGNALS_INSTALLED or threading.current_thread() is not threading.main_thread():
        return
    _SIGNALS_INSTALLED = True
    for sig in (signal.SIGTERM, signal.SIGINT):
        previous = signal.getsignal(sig)

        def handle(signum, frame, prior=previous):
            _close_active()
            if callable(prior):
                prior(signum, frame)
                return
            signal.signal(signum, signal.SIG_DFL)
            os.kill(os.getpid(), signum)

        signal.signal(sig, handle)


@functools.lru_cache(maxsize=4)
def _tmux_problem(tmux: str) -> str | None:
    """Why ``tmux`` cannot run a private server in this process/sandbox, or None."""
    with _socket_dir() as folder:
        sock = str(Path(folder) / "s")
        base = [tmux, "-u", "-S", sock, "-f", "/dev/null"]
        try:
            started = subprocess.run(
                [*base, "new-session", "-d", "-s", "t", "--", "/bin/sh", "-c", "sleep 5"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if started.returncode != 0:
                return (started.stderr.strip() or started.stdout.strip() or f"exit {started.returncode}").splitlines()[
                    -1
                ]
            # Under macOS Seatbelt, tmux new-session can exit 0 after failing to bind its AF_UNIX socket.
            shown = subprocess.run([*base, "capture-pane", "-p", "-t", "t"], capture_output=True, text=True, timeout=5)
            if shown.returncode != 0:
                detail = (started.stderr.strip() or shown.stderr.strip() or f"exit {shown.returncode}").splitlines()[-1]
                return detail
            return None
        except (OSError, subprocess.SubprocessError) as error:
            return str(error)
        finally:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                subprocess.run([tmux, "-S", sock, "kill-server"], capture_output=True, check=False, timeout=5)


def require_tmux(test: unittest.TestCase) -> str:
    """tmux's path; skips without it locally or inside a socket-denying sandbox, fails if missing in CI."""
    if os.name != "posix":
        raise unittest.SkipTest("the full-screen chat needs curses and a POSIX terminal")
    tmux = shutil.which("tmux")
    if not tmux:
        if os.environ.get("CI") and not os.environ.get("AUTOCODE_TOOL_CONTAINMENT_ID"):
            test.fail("tmux is required for the terminal screen tests in CI")
        raise unittest.SkipTest("tmux is not installed")
    if problem := _tmux_problem(tmux):
        raise unittest.SkipTest(f"tmux cannot start a terminal here: {problem}")
    return tmux


def open_pty(test: unittest.TestCase) -> tuple[int, int]:
    """A (leader, follower) pty pair, or SkipTest when an outer sandbox denies pty allocation."""
    import pty

    try:
        return pty.openpty()
    except OSError as error:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            test.fail(f"pty.openpty() is required in CI: {error}")
        raise unittest.SkipTest(f"pty allocation is unavailable in this sandbox: {error}") from error


class TerminalScreen:
    """One command in a ``cols`` by ``rows`` terminal; close() always tears the server down."""

    def __init__(self, argv, *, cwd, env, cols=100, rows=30, tmux="tmux"):
        _install_signal_cleanup()
        self._closed = False
        self._dir = _socket_dir()
        root = Path(self._dir.name)
        self._root = root
        self._lease = (root / "owner.lock").open("wb")
        fcntl.flock(self._lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        socket_path = str(root / "s")
        (root / "tmux.conf").write_text(CONFIG, encoding="utf-8")
        (root / "hold.py").write_text(HOLD, encoding="utf-8")
        self._status = root / "status"
        self._tmux = [tmux, "-u", "-S", socket_path, "-f", str(root / "tmux.conf")]
        _ACTIVE.add(self)
        try:
            # The server is started by this call, so the pane inherits exactly ``env``.
            self._run(
                "new-session",
                "-d",
                "-s",
                "t",
                "-x",
                str(cols),
                "-y",
                str(rows),
                "-c",
                str(cwd),
                "--",
                sys.executable,
                str(root / "hold.py"),
                str(self._status),
                str(root / "owner.lock"),
                tmux,
                socket_path,
                *argv,
                env=env,
            )
        except BaseException:
            self.close()
            raise

    # ---- reading ---------------------------------------------------------------------------

    def text(self) -> str:
        """The visible screen, one line per row, trailing spaces removed."""
        shown = self._run("capture-pane", "-p", "-t", "t").stdout
        return "\n".join(line.rstrip() for line in shown.splitlines())

    def _exit_code(self) -> int | None:
        if self._status.exists() and (status := self._status.read_text(encoding="utf-8").strip()):
            return int(status)
        return None

    def wait_for(self, condition, timeout=WAIT_SECONDS, what=None) -> str:
        """The screen once ``condition`` (text, or a function of the screen) holds; fails with it otherwise."""
        check = condition if callable(condition) else (lambda screen: condition in screen)
        deadline = time.monotonic() + timeout
        exited_at: float | None = None
        while True:
            screen = self.text()
            if check(screen):
                return screen
            now = time.monotonic()
            if (code := self._exit_code()) is not None:
                if exited_at is None:
                    exited_at = now
                elif now - exited_at >= EXIT_DRAIN_SECONDS:
                    raise AssertionError(
                        f"program exited with status {code} before showing {what or condition!r}; the screen:\n{screen}"
                    )
            if now > deadline:
                raise AssertionError(f"timed out waiting for {what or condition!r}; the screen:\n{screen}")
            time.sleep(POLL_SECONDS)

    def wait_for_all(self, *texts: str, timeout=WAIT_SECONDS) -> str:
        """The screen once every one of ``texts`` shows at the same time. A test that waits for one string
        and then asserts another reads a half-drawn frame whenever the screen is slower than the test."""
        return self.wait_for(lambda screen: all(text in screen for text in texts), timeout, what=texts)

    def exit_status(self, timeout=WAIT_SECONDS) -> int:
        """The program's exit status once it has exited."""
        deadline = time.monotonic() + timeout
        while True:
            if (code := self._exit_code()) is not None:
                return code
            if time.monotonic() > deadline:
                raise AssertionError(f"the program did not exit; the screen:\n{self.text()}")
            time.sleep(POLL_SECONDS)

    # ---- the keyboard ----------------------------------------------------------------------

    def type(self, text: str) -> None:
        """Type ``text`` literally, as keystrokes."""
        self._run("send-keys", "-t", "t", "-l", text)

    def keys(self, *names: str) -> None:
        """Press named keys: Enter, Escape, C-c, C-d, C-u, PPage, NPage, BSpace…"""
        self._run("send-keys", "-t", "t", *names)

    def paste(self, text: str) -> None:
        """Paste ``text`` as a terminal does: bracketed when the program asked for it."""
        source = self._root / "paste.txt"
        source.write_text(text, encoding="utf-8")
        self._run("load-buffer", "-b", "p", str(source))
        self._run("paste-buffer", "-p", "-d", "-b", "p", "-t", "t")

    def resize(self, cols: int, rows: int) -> None:
        self._run("resize-window", "-t", "t", "-x", str(cols), "-y", str(rows))

    # ---- lifecycle -------------------------------------------------------------------------

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        _ACTIVE.discard(self)
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run([*self._tmux, "kill-server"], capture_output=True, check=False, timeout=5)
        with contextlib.suppress(OSError):
            self._lease.close()
        with contextlib.suppress(OSError):
            self._dir.cleanup()
        shutil.rmtree(self._root, ignore_errors=True)

    def __enter__(self) -> TerminalScreen:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _run(self, *args, env=None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [*self._tmux, *args], capture_output=True, text=True, check=True, env=env, timeout=COMMAND_TIMEOUT
        )
