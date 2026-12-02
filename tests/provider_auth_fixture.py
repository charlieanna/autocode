"""An offline run whose Planner launch the provider rejects with HTTP 401 (#3860).

One scripted run for the CLI regression (tests/test_provider_auth_cli.py). No model is called:
the scripted Codex provider answers every stage, and only its first Planner launch reports the
rejected login.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
REJECTED = "SCENARIO_FAKE_LOGIN_REJECTED"
TIMEOUT = "SCENARIO_FAKE_LOGIN_TIMEOUT"


def _harness():
    """Import the scenario harness the way its own runner initializes it."""
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from scenarios import run  # noqa: F401, I001 - initialize the harness before importing it
    from harness import catalog, driver, project

    return catalog, driver, project


def _reject_once(bindir: Path, provider: Path) -> None:
    # This error belongs to this fixture, not the shared scenario fault catalog. Keep the
    # ordinary fake, timeout behavior and real scenario checks unchanged after the one
    # rejected login.
    (bindir / "codex").write_text(
        "#!/usr/bin/env python3\n"
        "import os\nimport runpy\nfrom pathlib import Path\n"
        f"fixture = runpy.run_path({str(provider)!r})\n"
        "owner = fixture['main'].__globals__\n"
        "ordinary_timeout = owner['auth_timeout_once']\n"
        "def reject_once(stage):\n"
        "    marker = Path(os.environ['SCENARIO_FAKE_CONFIG']).with_name('fake-login-rejected-draft_plan')\n"
        "    if stage != 'draft_plan' or marker.exists():\n"
        "        return ordinary_timeout(stage)\n"
        "    marker.touch()\n"
        "    owner['emit']({'type': 'error', 'sessionID': 'ses_rejected_login',\n"
        "        'error': {'name': 'APIError', 'data': {'statusCode': 401, 'message': 'Invalid API key'}}})\n"
        "    return 1\n"
        "owner['auth_timeout_once'] = reject_once\n"
        "raise SystemExit(fixture['main']())\n"
    )


def stopped_planner_run(root: Path, fault: str = REJECTED):
    """Start the scripted run under ``root`` and drive it until it stops at the Planner.

    Returns the driver (its ``run_dir`` set) and the stopped status view.
    """
    catalog, harness, layout = _harness()
    root = Path(root).resolve()
    scenario = catalog.load("bugfix-iso-weeks")
    for name in ("config", "codex-home"):
        (root / name).mkdir(parents=True, exist_ok=True)
    project = layout.materialize(scenario.seed, root / "project")
    flags, env = harness.fake_setup(scenario, root, scenario.reference)
    env.update(CODEX_HOME=str(root / "codex-home"))
    if fault == REJECTED:
        _reject_once(root / "bin", harness.FAKE_PROVIDER)
    else:
        env[fault] = "draft_plan:1"
    driver = harness.Driver(
        project, root, flags, env, autocode=harness.default_autocode(), max_steps=40, timeout_seconds=600
    )
    driver.call("start", task=scenario.brief)
    candidates = sorted((project / ".autocode" / "runs").glob("*/state.json"), key=lambda path: path.stat().st_mtime)
    if not candidates:
        last = driver.steps[-1]
        raise harness.DriveError(
            "the first CLI call did not create a run: " + (last["stderr_tail"] or last["stdout_tail"]).strip()[-500:]
        )
    driver.run_dir = candidates[-1].parent
    return driver, driver.until_stopped()
