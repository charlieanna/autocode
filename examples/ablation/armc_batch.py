"""Run a plain-agent arm on each scenario once, resuming what is missing.

Arm C by default (build_review.py). ``--script build_check.py`` runs arm D, and with the agent arguments
``--plan-scenario {scenario}`` arm E; ``{scenario}`` in an agent argument is each scenario's id.
"""

import argparse
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(os.environ.get("AUTOCODE_REPO", "/home/user/autocode"))
PRIV = ["setpriv", "--bounding-set=-sys_admin,-sys_ptrace"] if sys.platform.startswith("linux") else []


def done(out, scenario, label):
    for d in out.glob(f"*-{scenario}-{label}-*"):
        # Nothing but the random suffix may follow the label: `armd-haiku` is not a run of `armd`.
        rest = d.name.split(f"-{scenario}-{label}-", 1)[1]
        if "-" not in rest and (d / f"{scenario}-baseline" / "result.json").is_file():
            return True
    return False


def launch(scenario, a):
    arguments = " ".join(a.agent_args).replace("{scenario}", scenario)
    agent = f"{REPO}/.venv/bin/python {REPO}/scenarios/harness/{a.script} {{project}} {arguments}"
    cmd = [
        *PRIV,
        str(REPO / ".venv/bin/python"),
        str(REPO / "scenarios/run.py"),
        "baseline",
        scenario,
        "--baseline-command",
        agent.strip(),
        "--label",
        a.label,
        "--out",
        str(a.out),
        "--timeout-minutes",
        str(a.timeout_minutes),
        "--i-authorize-live-model-spend",
    ]
    env = {k: v for k, v in os.environ.items() if k != "OPENAI_API_KEY"}
    with (a.out / "logs" / f"{scenario}-{a.label}.log").open("a") as h:
        return subprocess.run(cmd, cwd=REPO, stdout=h, stderr=subprocess.STDOUT, env=env).returncode


p = argparse.ArgumentParser()
p.add_argument("list", type=Path)
p.add_argument("--out", type=Path, required=True)
p.add_argument("--label", default="armc")
p.add_argument("--script", default="build_review.py", help="the agent script in scenarios/harness")
p.add_argument("--jobs", type=int, default=3)
p.add_argument("--timeout-minutes", type=int, default=45)
p.add_argument("agent_args", nargs="*")
a = p.parse_args()
ids = [line.split("#")[0].strip() for line in a.list.read_text().splitlines() if line.split("#")[0].strip()]
(a.out / "logs").mkdir(parents=True, exist_ok=True)
todo = [s for s in ids if not done(a.out, s, a.label)]
print(f"{len(todo)} runs to start", flush=True)
with ThreadPoolExecutor(a.jobs) as pool:
    list(pool.map(lambda s: launch(s, a), todo))
print("batch finished", flush=True)
