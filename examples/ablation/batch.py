"""Run each scenario once per profile in PROFILES (default claude-tiers), resuming what is missing."""

import argparse
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(os.environ.get("AUTOCODE_REPO", "/home/user/autocode"))
PRIV = ["setpriv", "--bounding-set=-sys_admin,-sys_ptrace"] if sys.platform.startswith("linux") else []
PROFILES = tuple(os.environ.get("PROFILES", "claude-tiers").split(","))


def done(out, scenario, profile):
    for d in out.glob(f"*-{scenario}-{profile}-*"):
        rest = d.name.split(f"-{scenario}-{profile}-", 1)[1]
        if "-" not in rest and (d / "result.json").is_file():
            return True
    return False


def launch(item, out, minutes):
    scenario, profile = item
    log = out / "logs" / f"{scenario}-{profile}.log"
    cmd = [
        *PRIV,
        str(REPO / ".venv/bin/python"),
        str(REPO / "scenarios/run.py"),
        "run",
        scenario,
        "--profile",
        profile,
        "--i-authorize-live-model-spend",
        "--out",
        str(out),
        "--timeout-minutes",
        str(minutes),
    ]
    env = {k: v for k, v in os.environ.items() if k != "OPENAI_API_KEY"}
    with log.open("a") as h:
        return subprocess.run(cmd, cwd=REPO, stdout=h, stderr=subprocess.STDOUT, env=env).returncode


def main():
    p = argparse.ArgumentParser()
    p.add_argument("list", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--jobs", type=int, default=4)
    p.add_argument("--timeout-minutes", type=int, default=45)
    a = p.parse_args()
    ids = [line.split("#")[0].strip() for line in a.list.read_text().splitlines() if line.split("#")[0].strip()]
    (a.out / "logs").mkdir(parents=True, exist_ok=True)
    todo = [(s, pr) for s in ids for pr in PROFILES if not done(a.out, s, pr)]
    print(f"{len(todo)} runs to start", flush=True)
    with ThreadPoolExecutor(a.jobs) as pool:
        list(pool.map(lambda it: launch(it, a.out, a.timeout_minutes), todo))
    print("batch finished", flush=True)


main()
