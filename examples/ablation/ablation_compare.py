"""Score the three ablation arms on the same tasks with the same deliverable oracle.

Usage: ablation_compare.py LIST OUT [--arms a,b,c]
A = claude-tiers runs, B = claude-lean-verify runs, C = build_review baseline runs (label armc), all under OUT.
Every arm's delivered project is judged by verdict.evaluate (the oracle without the run record, as `compare`
judges a plain agent), so AutoCode-only process checks count for no arm. Results are cached in OUT/scores.json.
"""

import json
import math
import os
import statistics
import sys
from pathlib import Path

REPO = Path(os.environ.get("AUTOCODE_REPO", "/home/user/autocode"))
sys.path.insert(0, str(REPO / "scenarios"))
from harness import catalog, verdict  # noqa: E402

ZAI = {"input": 1.4, "cache_read": 0.26, "output": 4.4}  # per million, scenarios/api-pricing-2026-10-02.json


def find(out, s, label):
    for d in sorted(out.glob(f"*-{s}-{label}-*")):
        rest = d.name.split(f"-{s}-{label}-", 1)[1]
        if "-" in rest:
            continue
        if label.startswith("armc"):
            d = d / f"{s}-baseline"
        if (d / "result.json").is_file():
            return d
    return None


def score(scenario, d, arm):
    r = json.loads((d / "result.json").read_text())
    ev = verdict.evaluate(scenario, d / "project")
    checks = {c.name: c.ok for c in ev.checks}
    row = {
        "dir": str(d),
        "deliverable_ok": ev.passed,
        "hidden": checks.get("hidden_tests_pass"),
        "failing": [n for n, ok in checks.items() if not ok],
        "oracle_error": ev.error,
    }
    if arm == "C":
        br = d / "build_review.json"
        rec = json.loads(br.read_text()) if br.is_file() else {"calls": []}
        row.update(
            claimed=r.get("exit") == 0,
            secs=r.get("seconds") or 0,
            verdict=r.get("verdict"),
            claude_usd=sum(
                c.get("cost_usd") or 0
                for c in rec["calls"]
                if c["step"] != "review-1" and not c["step"].startswith("review")
            ),
            review_usd=sum(c.get("cost_usd") or 0 for c in rec["calls"] if c["step"].startswith("review")),
            review_tokens=[c.get("tokens") for c in rec["calls"] if c["step"].startswith("review")],
            steps=[(c["step"], c.get("verdict"), len(c.get("findings") or []), c.get("ok")) for c in rec["calls"]],
            stop=None if r.get("exit") == 0 else f"exit {r.get('exit')}",
        )
    else:
        state = d / "state.json"
        st = json.loads(state.read_text()) if state.is_file() else {}
        cost = r.get("cost") or {}
        by = {b["stage"]: b.get("spent_usd") or 0 for b in (cost.get("breakdown") or {}).get("by_stage") or []}
        row.update(
            claimed=r.get("runner_status") == "TASK_COMPLETE",
            secs=r.get("wall_seconds") or 0,
            verdict=r.get("verdict"),
            usd=cost.get("spent_usd") or 0,
            by_stage=by,
            stop=None
            if r.get("runner_status") == "TASK_COMPLETE"
            else (r.get("runner_status") or r.get("harness_error")),
            stages=(r.get("metrics") or {}).get("model_stage_names"),
        )
    return row


def kind(row):
    if row is None:
        return "missing"
    if row["claimed"]:
        return "correct" if row["deliverable_ok"] else "wrong, claimed done"
    return "stopped, delivery right" if row["deliverable_ok"] else "stopped"


def wilson(k, n, z=1.96):
    if not n:
        return (0, 0)
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (round(100 * (c - h)), round(100 * (c + h)))


def main():
    lst, out = Path(sys.argv[1]), Path(sys.argv[2])
    arms = {"A": "claude-tiers", "B": "claude-lean-verify", "C": "armc"}
    for extra in sys.argv[3:]:
        k, v = extra.split("=", 1)
        arms[k] = v
    ids = [l.split("#")[0].strip() for l in lst.read_text().splitlines() if l.split("#")[0].strip()]
    cache_file = out / "scores.json"
    cache = json.loads(cache_file.read_text()) if cache_file.is_file() else {}
    table = {}
    for s in ids:
        scenario = catalog.load(s)
        for arm, label in arms.items():
            d = find(out, s, label)
            key = f"{arm}:{s}:{d}"
            if d and key not in cache:
                cache[key] = score(scenario, d, "C" if label.startswith("armc") else arm)
                cache_file.write_text(json.dumps(cache, indent=1))
            table[(arm, s)] = cache.get(key) if d else None
    json.dump({f"{a}:{s}": v for (a, s), v in table.items()}, open(out / "table.json", "w"), indent=1)
    print(f"{'task':<36}" + "".join(f"{a:<34}" for a in arms))
    for s in ids:
        cells = []
        for a in arms:
            r = table[(a, s)]
            cells.append(
                "-"
                if r is None
                else f"{kind(r)[:20]:<20} {int(r['secs']):>5}s ${(r.get('usd') if 'usd' in r else r['claude_usd'] + r['review_usd']):5.2f}"
            )
        print(f"{s[:35]:<36}" + "".join(f"{c:<34}" for c in cells))
    print()
    for a in arms:
        rows = [table[(a, s)] for s in ids if table[(a, s)] is not None]
        n = len(rows)
        k = sum(kind(r) == "correct" for r in rows)
        kinds = {}
        for r in rows:
            kinds[kind(r)] = kinds.get(kind(r), 0) + 1
        usd = [(r.get("usd") if "usd" in r else r["claude_usd"] + r["review_usd"]) for r in rows]
        secs = [r["secs"] for r in rows]
        print(
            f"arm {a} ({arms[a]}): {n} runs; correct {k}/{n} {wilson(k, n)}; deliverable right {sum(r['deliverable_ok'] for r in rows)}; "
            f"hidden tests {sum(bool(r['hidden']) for r in rows)}/{sum(r['hidden'] is not None for r in rows)}; {kinds}; "
            f"time total {sum(secs) / 3600:.2f}h median {statistics.median(secs) if secs else 0:.0f}s; cost ${sum(usd):.2f} median ${statistics.median(usd) if usd else 0:.2f}"
        )


main()
