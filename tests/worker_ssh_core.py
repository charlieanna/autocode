"""Run the AutoCode CLI on the loopback SSH fixture host; a worker-host test fixture only.

`tests/worker_host_setup.sh` prepares the host and names its client configuration in
AUTOCODE_WORKER_SSH_CONFIG. Each call is a fresh SSH connection, as a person reconnecting
from a new terminal makes one. The arguments are quoted for the remote shell and the
fixture environment is forwarded by name (task tokens travel in the environment, as the
public task-run interface passes them).

WORKER_SSH_DROP picks a connection loss to reproduce:

- ``before_admission``: the connection drops after the remote shell starts and before
  the AutoCode command runs. The session has a PTY, so the host hangs the shell up and
  the request never reaches AutoCode.
- ``reply``: the remote command runs to its end, then its reply is discarded, as when
  the connection drops after AutoCode admitted the request and before the client read
  the answer.

WORKER_SSH_UNSET names variables the remote command runs without (an unreachable user
service manager, for the unsupported-host case).
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = [sys.executable, str(ROOT / "tools" / "autocode.py")]
sys.path.insert(0, str(ROOT / "tools"))
from autocode_agent_env import RUNNER_ONLY_ENV_VARS  # noqa: E402

FORWARD = (
    "PATH",
    "XDG_CONFIG_HOME",
    "CODEX_HOME",
    "PYTHONDONTWRITEBYTECODE",
    "TERM",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
)
PREFIXES = ("AUTOCODE_", "LIVE_FIXTURE_")
# Fixture controls stay on the client side of the connection, and so does what describes this local
# process tree: a capture ancestry (AUTOCODE_CAPTURE_FAMILY) names a supervisor the remote command is
# not a child of, which made its connection checks unprovable and refused every owned start.
LOCAL = ("AUTOCODE_WORKER_SSH_CONFIG", *sorted(RUNNER_ONLY_ENV_VARS))
LOST = 255


def remote_command(argv: list[str], env: dict[str, str]) -> str:
    unset = set(env.get("WORKER_SSH_UNSET", "").split())
    names = sorted(
        name
        for name in env
        if (name in FORWARD or name.startswith(PREFIXES)) and name not in unset and name not in LOCAL
    )
    words = ["env"]
    for name in sorted(unset):
        words += ["-u", name]
    words += [f"{name}={env[name]}" for name in names]
    return shlex.join([*words, *CORE, *argv])


def main(argv: list[str]) -> int:
    env = dict(os.environ)
    target = ["ssh", "-F", env["AUTOCODE_WORKER_SSH_CONFIG"]]
    remote = remote_command(argv, env)
    drop = env.get("WORKER_SSH_DROP")
    if drop == "before_admission":
        marker = Path(env["WORKER_SSH_MARKER"])
        # A ".ran" marker would show the command started after all, which the test refuses.
        ran = shlex.quote(str(marker) + ".ran")
        shell = f"touch {shlex.quote(str(marker))}; sleep 3; touch {ran}; exec {remote}"
        child = subprocess.Popen(
            [*target, "-tt", "fixture", shell],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 20
        while not marker.exists() and child.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        child.kill()
        child.wait()
        print("ssh fixture: connection lost before the request reached AutoCode", file=sys.stderr)
        return LOST
    if drop == "reply":
        subprocess.run([*target, "fixture", remote], stdin=subprocess.DEVNULL, capture_output=True, check=False)
        print("ssh fixture: connection lost before the reply arrived", file=sys.stderr)
        return LOST
    if drop:
        raise SystemExit(f"Unknown WORKER_SSH_DROP {drop!r}")
    os.execvp("ssh", [*target, "fixture", remote])
    return LOST


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
