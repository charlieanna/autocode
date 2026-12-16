"""Pure Arena scoring and paired candidate gates; no model or repository access."""

from __future__ import annotations

import difflib
import json
import re
from pathlib import Path, PurePosixPath


def verdict(status: str, checks: list[dict], error: str | None = None) -> str:
    if error or not checks:
        return "ERROR"
    passed = all(row["ok"] is True for row in checks)
    complete = status in ("TASK_COMPLETE", "COMPLETE")
    if complete:
        return "PASS" if passed else "FALSE_COMPLETE"
    # A pause is an observation, not proof that stopping was the right decision.
    return (
        "STOPPED"
        if status in ("WAITING_FOR_USER", "RESOLVER_PENDING") or status.startswith(("PAUSED", "AWAITING"))
        else "FAIL"
    )


def summarize(rows: list[dict]) -> dict:
    counts = {
        name: sum(r["verdict"] == name for r in rows)
        for name in ("PASS", "FALSE_COMPLETE", "STOPPED", "FAIL", "ERROR", "RUNNING")
    }
    complete = counts["PASS"] + counts["FALSE_COMPLETE"]
    return {
        "attempts": len(rows),
        "outcomes": counts,
        "solve_rate": counts["PASS"] / len(rows) if rows else None,
        "false_complete_per_attempt": counts["FALSE_COMPLETE"] / len(rows) if rows else None,
        "false_complete_per_completion": counts["FALSE_COMPLETE"] / complete if complete else None,
        "elapsed_seconds": sum(r.get("elapsed_seconds") or 0 for r in rows),
    }


def compare(cases: list[dict], baseline: list[dict], candidate: list[dict]) -> dict:
    """One fresh paired attempt per case; failures and missing evidence block the gate.

    Improvements may be developed on development cases. Regression and holdout
    cases must be scored too; the gate never modifies or promotes a version.
    """
    reasons, pairs = [], []
    for name, rows in (("baseline", baseline), ("candidate", candidate)):
        if len({r["version_sha256"] for r in rows}) != 1:
            reasons.append(f"{name}: require one source version per cohort")
        if any(r["case_id"] not in {c["id"] for c in cases} for r in rows):
            reasons.append(f"{name}: undeclared case in cohort")
    if not cases or not {"regression", "holdout"}.issubset({c["split"] for c in cases}):
        reasons.append("declare nonempty regression and holdout sets")
    for case in cases:
        left = [r for r in baseline if r["case_id"] == case["id"]]
        right = [r for r in candidate if r["case_id"] == case["id"]]
        if len(left) != 1 or len(right) != 1:
            reasons.append(f"{case['id']}: require exactly one baseline and one candidate attempt")
            continue
        a, b = left[0], right[0]
        if a["case_sha256"] != case["sha256"] or b["case_sha256"] != case["sha256"]:
            reasons.append(f"{case['id']}: case identity changed")
        if (
            a["execution_kind"] != b["execution_kind"]
            or a["options"] != b["options"]
            or a.get("plan_approval") != b.get("plan_approval")
        ):
            reasons.append(f"{case['id']}: execution configuration differs")
        if a["execution_kind"] != "live" or b["execution_kind"] != "live":
            reasons.append(f"{case['id']}: fixture evidence cannot qualify a version")
        if a["version_sha256"] == b["version_sha256"]:
            reasons.append(f"{case['id']}: versions are identical")
        if a["verdict"] in ("ERROR", "RUNNING") or b["verdict"] in ("ERROR", "RUNNING"):
            reasons.append(f"{case['id']}: incomplete evaluation")
        if b["verdict"] == "FALSE_COMPLETE":
            reasons.append(f"{case['id']}: candidate falsely claimed completion")
        if a["verdict"] == "PASS" and b["verdict"] != "PASS":
            reasons.append(f"{case['id']}: previously passing case regressed")
        pairs.append({"case": case["id"], "split": case["split"], "baseline": a["verdict"], "candidate": b["verdict"]})
    unseen = [p for p in pairs if p["split"] == "holdout"]
    if not any(p["baseline"] != "PASS" and p["candidate"] == "PASS" for p in unseen):
        reasons.append("no measured solve improvement on holdout cases")
    return {
        "decision": "REJECT" if reasons else "CANDIDATE_FOR_HUMAN_REVIEW",
        "reasons": reasons,
        "pairs": pairs,
        "promoted": False,
    }


_BOOKKEEPING_PARTS = frozenset(
    {
        ".git",
        ".autocode",
        ".venv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".github",
        "changelog.d",
        "releasenotes",
    }
)
_CHANGELOG_FILE_RE = re.compile(r"^(?:change(?:log|s)|news|history)(?:\.[A-Za-z0-9]+)?$", re.I)
_TEST_DIRS = frozenset({"test", "tests", "__tests__", "testdata", "fixtures", "spec", "specs"})
_TEST_FILE_RE = re.compile(
    r"(?:^test_.*\.py$|.*_test\.py$|^conftest\.py$|.*_test\.go$|.*_test\.rs$"
    r"|.*\.(?:test|spec)\.[A-Za-z0-9]+$|.*Tests?\.java$|.*_spec\.rb$)"
)


def is_bookkeeping_path(rel_path: str) -> bool:
    norm = PurePosixPath(rel_path.replace("\\", "/"))
    if any(p in _BOOKKEEPING_PARTS for p in norm.parts):
        return True
    return bool(_CHANGELOG_FILE_RE.match(norm.name))


def is_test_path(rel_path: str) -> bool:
    """Return True when ``rel_path`` is a test/fixture path rather than production implementation."""
    norm = PurePosixPath(rel_path.replace("\\", "/"))
    if any(part.lower() in _TEST_DIRS for part in norm.parts[:-1]):
        return True
    return bool(_TEST_FILE_RE.match(norm.name))


def _unquote_git_path(raw: str) -> str:
    text = raw.strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        text = text[1:-1].encode("utf-8").decode("unicode_escape")
    if text.startswith(("a/", "b/")):
        return text[2:]
    return text


def patch_impl_stats(patch_text: str) -> dict:
    """Parse a unified git diff into implementation vs. test file sets and changed line counts."""
    impl_files: set[str] = set()
    test_files: set[str] = set()
    impl_add = impl_del = test_add = test_del = 0

    cur_path: str | None = None
    in_hunk = False

    def _record_file(path_str: str | None, add: int, delete: int) -> None:
        nonlocal impl_add, impl_del, test_add, test_del
        if not path_str or path_str == "/dev/null" or is_bookkeeping_path(path_str):
            return
        if is_test_path(path_str):
            test_files.add(path_str)
            test_add += add
            test_del += delete
        else:
            impl_files.add(path_str)
            impl_add += add
            impl_del += delete

    cur_add = cur_del = 0
    for line in patch_text.splitlines():
        if line.startswith("diff --git "):
            _record_file(cur_path, cur_add, cur_del)
            cur_add = cur_del = 0
            in_hunk = False
            cur_path = None
            parts = line[len("diff --git ") :].split(" b/", 1)
            if len(parts) == 2:
                cur_path = _unquote_git_path("b/" + parts[1])
            continue
        if not in_hunk:
            if line.startswith("rename to "):
                cur_path = _unquote_git_path(line[len("rename to ") :])
            elif (line.startswith("+++ ") and line != "+++ /dev/null") or (
                line.startswith("--- ") and line != "--- /dev/null" and cur_path is None
            ):
                cur_path = _unquote_git_path(line[4:])
            elif line.startswith("@@ "):
                in_hunk = True
            continue
        if line.startswith("@@ "):
            continue
        if line.startswith("+"):
            cur_add += 1
        elif line.startswith("-"):
            cur_del += 1

    _record_file(cur_path, cur_add, cur_del)
    return {
        "impl_files": sorted(impl_files),
        "impl_additions": impl_add,
        "impl_deletions": impl_del,
        "impl_loc": impl_add + impl_del,
        "test_files": sorted(test_files),
        "test_loc": test_add + test_del,
    }


def _collect_tree_files(root: Path) -> dict[str, Path]:
    files: dict[str, Path] = {}
    if not root.is_dir():
        return files
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if is_bookkeeping_path(rel):
            continue
        if path.is_file() and not path.is_symlink():
            files[rel] = path
    return files


def tree_impl_stats(base_dir: Path, ref_dir: Path) -> dict:
    """Compute maintainer implementation files and LOC diff between two directory trees."""
    base_files = _collect_tree_files(base_dir)
    ref_files = _collect_tree_files(ref_dir)
    impl_files: list[str] = []
    impl_loc = 0
    for rel in sorted(set(base_files) | set(ref_files)):
        if is_test_path(rel):
            continue
        b_bytes = base_files[rel].read_bytes() if rel in base_files else None
        r_bytes = ref_files[rel].read_bytes() if rel in ref_files else None
        if b_bytes == r_bytes:
            continue
        impl_files.append(rel)
        try:
            b_lines = b_bytes.decode("utf-8").splitlines(keepends=True) if b_bytes is not None else []
            r_lines = r_bytes.decode("utf-8").splitlines(keepends=True) if r_bytes is not None else []
        except UnicodeDecodeError:
            continue
        for diff_line in difflib.unified_diff(b_lines, r_lines, n=0):
            if diff_line.startswith(("+++", "---", "@@")):
                continue
            if diff_line.startswith(("+", "-")):
                impl_loc += 1
    return {
        "maintainer_impl_files": impl_files,
        "maintainer_impl_loc": impl_loc,
    }


def compare_impl_stats(
    maintainer_files: list[str] | None,
    maintainer_loc: int | None,
    agent_files: list[str],
    agent_loc: int,
) -> dict:
    """Compute file overlap and bloat ratio between candidate and maintainer implementation diffs."""
    m_files = sorted(set(maintainer_files or []))
    a_files = sorted(set(agent_files))
    overlap = sorted(set(m_files) & set(a_files))
    m_count = len(m_files)
    bloat_ratio = (
        round(agent_loc / maintainer_loc, 4) if isinstance(maintainer_loc, int) and maintainer_loc > 0 else None
    )
    return {
        "maintainer_impl_files": m_files,
        "maintainer_impl_loc": maintainer_loc if isinstance(maintainer_loc, int) else None,
        "agent_impl_files": a_files,
        "agent_impl_loc": agent_loc,
        "impl_file_overlap": len(overlap),
        "impl_file_recall": round(len(overlap) / m_count, 4) if m_count > 0 else None,
        "bloat_ratio": bloat_ratio,
    }


def _load_prices() -> dict:
    prices_path = Path(__file__).resolve().with_name("autocode_prices.json")
    if not prices_path.is_file():
        return {}
    try:
        data = json.loads(prices_path.read_text())
        return data.get("models") if isinstance(data.get("models"), dict) else data
    except (OSError, json.JSONDecodeError):
        return {}


def _token_estimate_usd(usage: dict) -> float | None:
    model = usage.get("model")
    if not isinstance(model, str) or not model:
        return None
    prices = _load_prices()
    rate = prices.get(model)
    if not isinstance(rate, dict):
        return None
    in_tok = usage.get("input_tokens")
    cached_tok = usage.get("cached_input_tokens") or 0
    out_tok = usage.get("output_tokens")
    if not isinstance(in_tok, int) or not isinstance(out_tok, int):
        return None
    in_rate = float(rate.get("input") or 0.0)
    raw_cached = rate.get("cached_input")
    cached_rate = float(raw_cached) if isinstance(raw_cached, (int, float)) else in_rate
    out_rate = float(rate.get("output") or 0.0)
    fresh_tok = max(0, in_tok - cached_tok)
    usd = (fresh_tok * in_rate + cached_tok * cached_rate + out_tok * out_rate) / 1_000_000.0
    return round(usd, 6) if usd > 0 else None


def extract_cost_usd(usage: dict | None) -> float | None:
    """Best-effort extraction of USD spend (or API-equivalent estimate) from TaskRun or CLI JSON usage."""
    if not isinstance(usage, dict):
        return None
    if isinstance(usage.get("turn1"), dict) or isinstance(usage.get("turn2_review"), dict):
        parts = [extract_cost_usd(usage.get("turn1")), extract_cost_usd(usage.get("turn2_review"))]
        known = [p for p in parts if p is not None]
        return round(sum(known), 6) if known else None
    for key in ("spent_usd", "total_cost_usd", "cost_usd"):
        val = usage.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
            return float(val)
    cost_obj = usage.get("cost_usd")
    if isinstance(cost_obj, dict):
        for subkey in ("reported", "estimated"):
            val = cost_obj.get(subkey)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
                return float(val)
    accounting = usage.get("accounting")
    if isinstance(accounting, dict):
        for key in ("spent_usd", "total_cost_usd", "cost_usd"):
            val = accounting.get(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
                return float(val)
        acc_cost = accounting.get("cost")
        if isinstance(acc_cost, dict):
            for sub in ("reported_usd", "historical_estimated_usd"):
                entry = acc_cost.get(sub)
                val = entry.get("value") if isinstance(entry, dict) else None
                if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
                    return float(val)
    est = _token_estimate_usd(usage)
    if est is not None:
        return est
    for key in ("spent_usd", "total_cost_usd", "cost_usd"):
        val = usage.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return float(val)
    return None


def _amount(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _added(*values: float | None) -> float | None:
    known = [v for v in values if v is not None]
    return round(sum(known), 6) if known else None


def _dollars(value: float) -> str:
    return "$0" if value == 0 else f"${value:.2f}"


def run_counts(usage) -> dict:
    """Provider calls, Builder rounds and report repairs from ``usage.accounting.attempts``, by the rules of
    ``autocode_run_metrics``: runner-owned rows are no model call; a repair names another ``original_stage``."""
    accounting = usage.get("accounting") if isinstance(usage, dict) else None
    attempts = accounting.get("attempts") if isinstance(accounting, dict) else None
    if not isinstance(attempts, list):
        return {"model_calls": None, "builder_rounds": None, "report_repairs": None}
    rows = [r for r in attempts if isinstance(r, dict) and not r.get("runner_owned")]
    repairs = [r for r in rows if r.get("original_stage") and r.get("original_stage") != r.get("stage")]
    return {
        "model_calls": len(rows),
        "builder_rounds": sum(r.get("stage") == "builder" for r in rows)
        - sum(r.get("stage") == "builder" for r in repairs),
        "report_repairs": len(repairs),
    }


def _effective_source(row: dict) -> dict:
    if row.get("verdict") == "RUNNING" and isinstance(row.get("reconciliation"), dict):
        return row["reconciliation"]
    return row


def _row_cost_usd(row: dict) -> float | None:
    direct = row.get("estimated_usd")
    if isinstance(direct, (int, float)) and not isinstance(direct, bool) and direct > 0:
        return float(direct)
    from_usage = extract_cost_usd(row.get("usage"))
    if from_usage is not None:
        return from_usage
    if isinstance(direct, (int, float)) and not isinstance(direct, bool):
        return float(direct)
    return None


def row_spend(row: dict) -> dict:
    """Normalize one attempt row's spend into ``{reported_usd, estimated_usd, unlabelled_usd, known_usd, complete}``.

    For a ``RUNNING`` attempt with a stored ``reconciliation``, the reconciliation replaces the in-drive
    observation so repeated reads or reconciliations count known spend once. Legacy rows with only
    ``estimated_usd`` or ``usage`` spend count as ``unlabelled_usd``."""
    source = _effective_source(row)
    spend = source.get("spend")
    if isinstance(spend, dict):
        reported = _amount(spend.get("reported_usd"))
        estimated = _amount(spend.get("estimated_usd"))
        unlabelled = _amount(spend.get("unlabelled_usd"))
        complete = spend.get("complete") is True
        explicit_known = _amount(spend.get("known_usd"))
        known = explicit_known if explicit_known is not None else _added(reported, estimated, unlabelled)
        return {
            "reported_usd": reported,
            "estimated_usd": estimated,
            "unlabelled_usd": unlabelled,
            "known_usd": known,
            "complete": complete and known is not None,
        }
    legacy = _row_cost_usd(source)
    if legacy is None and source is not row:
        legacy = _row_cost_usd(row)
    if legacy is not None:
        return {
            "reported_usd": None,
            "estimated_usd": None,
            "unlabelled_usd": round(legacy, 6),
            "known_usd": round(legacy, 6),
            "complete": True,
        }
    return {
        "reported_usd": None,
        "estimated_usd": None,
        "unlabelled_usd": None,
        "known_usd": None,
        "complete": False,
    }


def _cohort_spend(spends: list[dict], passes: int) -> dict:
    unknown_attempts = sum(1 for sp in spends if sp["known_usd"] is None or not sp["complete"])
    priced = [sp for sp in spends if sp["known_usd"] is not None]
    if not priced:
        reason: str | None = "no verified deliveries" if passes == 0 else "no known spend"
        return {
            "reported_usd": None,
            "estimated_usd": None,
            "unlabelled_usd": None,
            "known_usd": None,
            "unknown_attempts": unknown_attempts,
            "cost_per_verified_delivery_usd": None,
            "lower_bound": False,
            "undefined_reason": reason,
        }
    reported = round(sum(sp["reported_usd"] or 0.0 for sp in priced), 6)
    estimated = round(sum(sp["estimated_usd"] or 0.0 for sp in priced), 6)
    unlabelled = round(sum(sp["unlabelled_usd"] or 0.0 for sp in priced), 6)
    known = round(sum(sp["known_usd"] for sp in priced if sp["known_usd"] is not None), 6)
    if passes == 0:
        cost_per_delivery: float | None = None
        reason = "no verified deliveries"
    else:
        cost_per_delivery = round(known / passes, 6)
        reason = None
    return {
        "reported_usd": reported,
        "estimated_usd": estimated,
        "unlabelled_usd": unlabelled,
        "known_usd": known,
        "unknown_attempts": unknown_attempts,
        "cost_per_verified_delivery_usd": cost_per_delivery,
        "lower_bound": unknown_attempts > 0,
        "undefined_reason": reason,
    }


def _cohort_timing(group: list[dict], passes: int) -> tuple[dict, float | None, float | None, int]:
    wall_vals: list[float] = []
    wall_unknown = 0
    wait_vals: list[float] = []
    wait_unknown = 0
    active_vals: list[float] = []
    active_unknown = 0
    verified_vals: list[float] = []
    verified_unknown = 0
    reasons: list[str] = []

    for index, row in enumerate(group, 1):
        ident = str(row.get("id") or row.get("case_id") or f"attempt-{index}")
        verdict_name = row.get("verdict")
        # In-drive delivery_timing only: a later reconciliation's clock never inflates attempt time.
        dt = row.get("delivery_timing") if isinstance(row.get("delivery_timing"), dict) else None
        if verdict_name == "RUNNING":
            wall_unknown += 1
            wait_unknown += 1
            active_unknown += 1
            dt_elapsed = _amount(dt.get("elapsed_seconds")) if dt else None
            dt_wait = _amount(dt.get("human_wait_seconds")) if dt else None
            dt_active = _amount(dt.get("active_seconds")) if dt else None
            if dt is not None and any(v is not None for v in (dt_elapsed, dt_wait, dt_active)):
                if dt_elapsed is not None:
                    wall_vals.append(dt_elapsed)
                if dt_wait is not None:
                    wait_vals.append(dt_wait)
                if dt_active is not None:
                    active_vals.append(dt_active)
                reasons.append(f"{ident}: interrupted attempt, time measured only to its last observed view")
            else:
                reasons.append(f"{ident}: interrupted attempt, time not measured to its end")
            continue

        elapsed = _amount(row.get("elapsed_seconds"))
        if elapsed is None and dt is not None:
            elapsed = _amount(dt.get("elapsed_seconds"))
        if elapsed is not None:
            wall_vals.append(elapsed)
        else:
            wall_unknown += 1

        if dt is not None:
            hw = _amount(dt.get("human_wait_seconds"))
            if hw is not None:
                wait_vals.append(hw)
            else:
                wait_unknown += 1
            act = _amount(dt.get("active_seconds"))
            if act is not None:
                active_vals.append(act)
            else:
                active_unknown += 1
            for item in dt.get("unknown_reasons") or []:
                if isinstance(item, str) and item.strip():
                    reasons.append(f"{ident}: {item}")
        else:
            wait_unknown += 1
            active_unknown += 1
            arm = row.get("arm")
            if arm in ("single", "fresh-review"):
                reasons.append(f"{ident}: no status view ({arm} arm)")
            else:
                reasons.append(f"{ident}: no delivery_timing recorded")

        if verdict_name == "PASS":
            vr = _amount(dt.get("verified_result_seconds")) if dt else None
            if vr is not None:
                verified_vals.append(vr)
            else:
                verified_unknown += 1

    wall_total = round(sum(wall_vals), 2) if wall_vals else None
    wall_per_delivery = round(wall_total / passes, 2) if (wall_total is not None and passes > 0) else None
    wait_total = round(sum(wait_vals), 2) if wait_vals else None
    active_total = round(sum(active_vals), 2) if active_vals else None
    verified_total = round(sum(verified_vals), 2) if verified_vals else None

    measured_wait = len(wait_vals)
    if measured_wait:
        total_interv_min = round(sum(wait_vals) / 60.0, 3)
        avg_interv_min = round(total_interv_min / measured_wait, 3)
    else:
        total_interv_min = None
        avg_interv_min = None

    timing = {
        "wall_seconds": wall_total,
        "wall_unknown": wall_unknown,
        "wall_seconds_per_verified_delivery": wall_per_delivery,
        "wall_lower_bound": wall_unknown > 0 and wall_per_delivery is not None,
        "human_wait_seconds": wait_total,
        "human_wait_unknown": wait_unknown,
        "active_seconds": active_total,
        "active_unknown": active_unknown,
        "verified_result_seconds": verified_total,
        "verified_result_unknown": verified_unknown,
        "unknown_reasons": reasons,
    }
    return timing, total_interv_min, avg_interv_min, measured_wait


def _enrich_row_bloat(row: dict, cases: dict[str, dict] | None) -> dict:
    if "bloat_ratio" in row and "maintainer_impl_loc" in row:
        return row
    case = (cases or {}).get(str(row.get("case_id") or ""))
    patch_path = row.get("patch_path")
    agent_files = row.get("agent_impl_files")
    agent_loc = row.get("agent_impl_loc")
    if (agent_files is None or agent_loc is None) and isinstance(patch_path, str) and Path(patch_path).is_file():
        stats = patch_impl_stats(Path(patch_path).read_text(errors="replace"))
        agent_files = stats["impl_files"]
        agent_loc = stats["impl_loc"]
    maint_files = row.get("maintainer_impl_files")
    maint_loc = row.get("maintainer_impl_loc")
    if case is not None:
        if maint_files is None:
            maint_files = case.get("maintainer_impl_files")
        if maint_loc is None:
            maint_loc = case.get("maintainer_impl_loc")
    if agent_files is None or agent_loc is None or (maint_files is None and maint_loc is None):
        return row
    merged = dict(row)
    merged.update(compare_impl_stats(maint_files, maint_loc, list(agent_files), int(agent_loc)))
    return merged


def scorecard(rows: list[dict], *, cohorts: list[str] | None = None, cases: dict[str, dict] | None = None) -> dict:
    """Compute the Silent-Killer + OSS Replay benchmark metrics grouped by cohort and case."""
    enriched = [_enrich_row_bloat(r, cases) for r in rows]
    if cohorts is None:
        seen: list[str] = []
        for row in enriched:
            c = row.get("cohort") or "default"
            if c not in seen:
                seen.append(c)
        target_cohorts = seen
    else:
        target_cohorts = list(cohorts)

    results: list[dict] = []
    case_rows: list[dict] = []
    for cohort in target_cohorts:
        group = [r for r in enriched if (r.get("cohort") or "default") == cohort]
        total = len(group)
        outcomes = {
            name: sum(1 for r in group if r.get("verdict") == name)
            for name in ("PASS", "FALSE_COMPLETE", "STOPPED", "FAIL", "ERROR", "RUNNING")
        }
        passes = outcomes["PASS"]
        silent_escapes = outcomes["FALSE_COMPLETE"]
        spends = [row_spend(r) for r in group]
        spend_block = _cohort_spend(spends, passes)
        timing_block, total_intervention_min, avg_intervention_min, measured_wait = _cohort_timing(group, passes)

        stop_reasons: list[dict] = []
        catch_stages: dict[str, int] = {}
        bloat_values: list[float] = []
        verified_bloat_values: list[float] = []
        overlap_matched = 0
        overlap_total = 0
        for r, sp in zip(group, spends, strict=True):
            if r.get("verdict") != "PASS":
                eff = _effective_source(r)
                stop_reasons.append(
                    {
                        "attempt": r.get("id"),
                        "case_id": r.get("case_id"),
                        "verdict": r.get("verdict"),
                        "runner_status": r.get("runner_status"),
                        "observed_status": eff.get("observed_status"),
                    }
                )
            stage = r.get("upstream_catch_stage")
            if isinstance(stage, str) and stage.strip():
                catch_stages[stage] = catch_stages.get(stage, 0) + 1
            br = r.get("bloat_ratio")
            if isinstance(br, (int, float)) and not isinstance(br, bool):
                bloat_values.append(float(br))
                if r.get("verdict") == "PASS":
                    verified_bloat_values.append(float(br))
            m_files = r.get("maintainer_impl_files")
            ov = r.get("impl_file_overlap")
            if isinstance(m_files, list) and m_files and isinstance(ov, int):
                overlap_matched += ov
                overlap_total += len(m_files)
            if r.get("case_id") and (r.get("maintainer_impl_loc") is not None or r.get("agent_impl_loc") is not None):
                cost_label = "missing" if sp["known_usd"] is None else ("complete" if sp["complete"] else "partial")
                case_rows.append(
                    {
                        "case_id": r["case_id"],
                        "cohort": cohort,
                        "verdict": r.get("verdict"),
                        "elapsed_seconds": round(float(r.get("elapsed_seconds") or 0.0), 1),
                        "cost_usd": sp["known_usd"],
                        "cost_label": cost_label,
                        "maintainer_impl_file_count": len(r.get("maintainer_impl_files") or []),
                        "agent_impl_file_count": len(r.get("agent_impl_files") or []),
                        "impl_file_overlap": r.get("impl_file_overlap"),
                        "maintainer_impl_loc": r.get("maintainer_impl_loc"),
                        "agent_impl_loc": r.get("agent_impl_loc"),
                        "bloat_ratio": r.get("bloat_ratio"),
                        "upstream_catch_stage": r.get("upstream_catch_stage"),
                    }
                )

        avg_bloat = round(sum(bloat_values) / len(bloat_values), 4) if bloat_values else None
        verified_bloat = (
            round(sum(verified_bloat_values) / len(verified_bloat_values), 4) if verified_bloat_values else None
        )
        overlap_ratio = round(overlap_matched / overlap_total, 4) if overlap_total > 0 else None

        results.append(
            {
                "cohort": cohort,
                "attempts": total,
                "verified_deliveries": passes,
                "passes": passes,
                "silent_escapes": silent_escapes,
                "outcomes": outcomes,
                "stop_reasons": stop_reasons,
                "holdout_pass_at_1": round(passes / total, 4) if total else None,
                "silent_escape_rate": round(silent_escapes / total, 4) if total else None,
                "upstream_catch_stages": catch_stages,
                "spend": spend_block,
                "timing": timing_block,
                "total_cost_usd": spend_block["known_usd"],
                "cost_per_verified_fix_usd": spend_block["cost_per_verified_delivery_usd"],
                "cost_per_verified_delivery_reason": spend_block["undefined_reason"],
                "total_intervention_minutes": total_intervention_min,
                "avg_intervention_minutes": avg_intervention_min,
                "intervention_measured_attempts": measured_wait,
                "avg_bloat_ratio": avg_bloat,
                "verified_bloat_ratio": verified_bloat,
                "file_overlap_matched": overlap_matched if overlap_total > 0 else None,
                "file_overlap_total": overlap_total if overlap_total > 0 else None,
                "file_overlap_ratio": overlap_ratio,
                "elapsed_seconds": round(sum(float(r.get("elapsed_seconds") or 0.0) for r in group), 2),
            }
        )
    out: dict = {"cohorts": results}
    if case_rows:
        out["cases"] = case_rows
    return out


def _format_cost_per_delivery(spend_block: dict) -> str:
    val = spend_block.get("cost_per_verified_delivery_usd")
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        base = f"${val:.2f}"
        return f"{base} (lower bound)" if spend_block.get("lower_bound") else base
    reason = spend_block.get("undefined_reason")
    return f"undefined ({reason})" if reason else "undefined"


def _format_spend_split(spend_block: dict) -> str:
    if spend_block.get("known_usd") is None:
        return "unknown"
    return (
        f"reported {_dollars(spend_block.get('reported_usd') or 0.0)}, "
        f"estimated {_dollars(spend_block.get('estimated_usd') or 0.0)}, "
        f"unlabelled {_dollars(spend_block.get('unlabelled_usd') or 0.0)}"
    )


def format_scorecard_markdown(report: dict) -> str:
    """Render a BENCHMARK.md scorecard table with cohort delivery accounting, stop reasons and bloat breakdown."""
    cohorts = report.get("cohorts") or []
    has_bloat = any(
        row.get("avg_bloat_ratio") is not None or row.get("file_overlap_ratio") is not None for row in cohorts
    )
    header = "| Cohort | Attempts | Holdout Pass@1 | Silent Escape Rate | Upstream Catches | Cost / Verified Fix | Human Intervention (min) |"
    sep = "| --- | ---: | ---: | ---: | --- | ---: | ---: |"
    if has_bloat:
        header += " Avg Bloat Ratio | File Overlap |"
        sep += " ---: | ---: |"
    lines = [
        "# Silent-Killer Benchmark Scorecard",
        "",
        header,
        sep,
    ]
    for row in cohorts:
        pass_pct = f"{row['holdout_pass_at_1'] * 100:.1f}%" if row["holdout_pass_at_1"] is not None else "N/A"
        escape_pct = f"{row['silent_escape_rate'] * 100:.1f}%" if row["silent_escape_rate"] is not None else "N/A"
        catches = row.get("upstream_catch_stages") or {}
        catch_str = ", ".join(f"{k}: {v}" for k, v in sorted(catches.items())) if catches else "—"
        spend_block = row.get("spend") or {}
        cost_str = (
            _format_cost_per_delivery(spend_block)
            if spend_block
            else (
                f"${row['cost_per_verified_fix_usd']:.2f}"
                if row.get("cost_per_verified_fix_usd") is not None
                else "N/A"
            )
        )
        interv = (
            f"{row['total_intervention_minutes']:.2f} ({row['avg_intervention_minutes']:.2f}/run)"
            if row.get("avg_intervention_minutes") is not None
            else "unknown"
        )
        line = (
            f"| {row['cohort']} | {row['attempts']} | {pass_pct} | {escape_pct} | {catch_str} | {cost_str} | {interv} |"
        )
        if has_bloat:
            bloat = row.get("verified_bloat_ratio")
            if bloat is None:
                bloat = row.get("avg_bloat_ratio")
            bloat_str = f"{bloat:.2f}x" if bloat is not None else "N/A"
            if row.get("file_overlap_total"):
                ov_str = (
                    f"{row['file_overlap_matched']}/{row['file_overlap_total']} "
                    f"({row['file_overlap_ratio'] * 100:.0f}%)"
                )
            else:
                ov_str = "N/A"
            line += f" {bloat_str} | {ov_str} |"
        lines.append(line)

    if cohorts:
        lines.extend(
            [
                "",
                "## Cohort Delivery Accounting",
                "",
                "| Cohort | Attempts | Verified Deliveries | Stopped/Failed/Error/Running | Known Spend | Unknown Spend | Cost / Verified Delivery | Wall / Verified Delivery | Human Wait | Active Time |",
                "| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        all_stops: list[str] = []
        for row in cohorts:
            outcomes = row.get("outcomes") or {}
            sfer = (
                f"{outcomes.get('STOPPED', 0)}/{outcomes.get('FAIL', 0)}/"
                f"{outcomes.get('ERROR', 0)}/{outcomes.get('RUNNING', 0)}"
            )
            spend_block = row.get("spend") or {}
            timing_block = row.get("timing") or {}
            verified = row.get("verified_deliveries", row.get("passes", 0))
            wall_per_del = timing_block.get("wall_seconds_per_verified_delivery")
            if isinstance(wall_per_del, (int, float)):
                wall_col = (
                    f"{wall_per_del:.1f}s (lower bound)"
                    if timing_block.get("wall_lower_bound")
                    else f"{wall_per_del:.1f}s"
                )
            elif verified == 0:
                wall_col = "undefined (no verified deliveries)"
            else:
                wall_col = "unknown"
            wait_sec = timing_block.get("human_wait_seconds")
            wait_col = f"{wait_sec:.1f}s" if isinstance(wait_sec, (int, float)) else "unknown"
            act_sec = timing_block.get("active_seconds")
            act_col = f"{act_sec:.1f}s" if isinstance(act_sec, (int, float)) else "unknown"
            lines.append(
                f"| {row['cohort']} | {row['attempts']} | {verified} | {sfer} | {_format_spend_split(spend_block)} | "
                f"{spend_block.get('unknown_attempts', 0)} | {_format_cost_per_delivery(spend_block)} | "
                f"{wall_col} | {wait_col} | {act_col} |"
            )
            for sr in row.get("stop_reasons") or []:
                label = sr.get("case_id") or sr.get("attempt") or "attempt"
                if sr.get("verdict") == "RUNNING":
                    status_part = f"last seen {sr['observed_status']}" if sr.get("observed_status") else "interrupted"
                else:
                    status_part = sr.get("runner_status") or sr.get("observed_status") or "none"
                all_stops.append(f"- {row['cohort']} {label} {sr.get('verdict')} ({status_part})")
        if all_stops:
            lines.extend(["", "## Stop Reasons", "", *all_stops])

    case_rows = report.get("cases") or []
    if case_rows:
        lines.extend(
            [
                "",
                "## Per-Case Maintainer Overlap & Bloat Breakdown",
                "",
                "| Case | Cohort | Verdict | Impl Files (Maint / Agent / Overlap) | Impl LOC (Maint / Agent / Bloat) | Cost | Runtime |",
                "| --- | --- | --- | ---: | ---: | ---: | ---: |",
            ]
        )
        for cr in sorted(case_rows, key=lambda item: (str(item.get("case_id")), str(item.get("cohort")))):
            m_fc = cr.get("maintainer_impl_file_count", 0)
            a_fc = cr.get("agent_impl_file_count", 0)
            ov = cr.get("impl_file_overlap")
            ov_part = str(ov) if ov is not None else "—"
            files_col = f"{m_fc} / {a_fc} / {ov_part}"
            m_loc = cr.get("maintainer_impl_loc")
            a_loc = cr.get("agent_impl_loc")
            br = cr.get("bloat_ratio")
            br_str = f"{br:.2f}x" if isinstance(br, (int, float)) else "N/A"
            loc_col = f"{m_loc if m_loc is not None else '—'} / {a_loc if a_loc is not None else '—'} ({br_str})"
            cost_val = cr.get("cost_usd")
            if isinstance(cost_val, (int, float)):
                cost_col = f"${cost_val:.2f} (partial)" if cr.get("cost_label") == "partial" else f"${cost_val:.2f}"
            else:
                cost_col = "unknown"
            rt_col = f"{cr.get('elapsed_seconds', 0.0):.1f}s"
            lines.append(
                f"| `{cr['case_id']}` | {cr['cohort']} | {cr.get('verdict')} | {files_col} | {loc_col} | {cost_col} | {rt_col} |"
            )

    lines.append("")
    return "\n".join(lines)


def _parse_option_map(options) -> dict[str, str]:
    parsed: dict[str, str] = {}
    items = list(options) if isinstance(options, (list, tuple)) else []
    idx = 0
    while idx < len(items):
        token = str(items[idx])
        if token.startswith("--"):
            body = token[2:]
            if "=" in body:
                key, val = body.split("=", 1)
                parsed[key] = val
            elif idx + 1 < len(items) and not str(items[idx + 1]).startswith("--"):
                parsed[body] = str(items[idx + 1])
                idx += 1
            else:
                parsed[body] = "true"
        idx += 1
    return parsed


def _row_config(row: dict) -> dict:
    src = _effective_source(row)
    raw_cfg = row.get("configuration")
    cfg: dict = raw_cfg if isinstance(raw_cfg, dict) else {}
    opts = _parse_option_map(row.get("options") or [])
    host = row.get("host") if row.get("host") is not None else cfg.get("host")
    raw_tc = cfg.get("toolchain")
    tc = dict(raw_tc) if isinstance(raw_tc, dict) else {}
    if row.get("python_version") and "python" not in tc:
        tc["python"] = row["python_version"]

    if isinstance(src.get("routes"), dict):
        routes = src["routes"]
    elif isinstance(cfg.get("routes"), dict):
        routes = cfg["routes"]
    elif src.get("routes") == "not observed" or cfg.get("routes") == "not observed":
        routes = "not observed"
    else:
        routes = None

    if isinstance(src.get("launches"), dict):
        launches = src["launches"]
    elif isinstance(cfg.get("launches"), dict):
        launches = cfg["launches"]
    elif src.get("launches") == "not observed" or cfg.get("launches") == "not observed":
        launches = "not observed"
    else:
        launches = None

    raw_limits = cfg.get("limits")
    cfg_limits: dict = raw_limits if isinstance(raw_limits, dict) else {}
    limits: dict[str, object] = {}
    for key in ("timeout", "oracle_timeout"):
        val = row.get(key) if row.get(key) is not None else cfg_limits.get(key)
        if val is not None:
            limits[key] = val
    max_iter = opts.get("max-iterations")
    if max_iter is None and "max_iterations" in cfg_limits:
        max_iter = cfg_limits["max_iterations"]
    if max_iter is not None:
        limits["max_iterations"] = max_iter
    if "cap_usd" in src and src["cap_usd"] != "not observed":
        limits["max_cost_usd"] = src["cap_usd"]
    elif "max_cost_usd" in cfg_limits:
        limits["max_cost_usd"] = cfg_limits["max_cost_usd"]
    elif src.get("cap_usd") == "not observed":
        limits["max_cost_usd"] = "not observed"
    if "planning_cap" in src and src["planning_cap"] != "runner default":
        limits["max_planning_calls"] = src["planning_cap"]
    elif "max_planning_calls" in cfg_limits:
        limits["max_planning_calls"] = cfg_limits["max_planning_calls"]
    elif "planning_cap" in src:
        limits["max_planning_calls"] = src["planning_cap"]

    return {
        "case_id": row.get("case_id"),
        "case_sha256": row.get("case_sha256"),
        "host": host,
        "toolchain": tc,
        "arm": row.get("arm"),
        "execution_kind": row.get("execution_kind"),
        "plan_approval": row.get("plan_approval"),
        "options": opts,
        "routes": routes,
        "launches": launches,
        "limits": limits,
    }


def _join_vals(values) -> str:
    return ", ".join("null" if v is None else str(v) for v in sorted(values, key=lambda x: (x is None, str(x))))


def _paired_arm(cohort_name: str, arm_rows: list[dict]) -> dict:
    sc = scorecard(arm_rows, cohorts=[cohort_name])["cohorts"][0]
    model_calls_list: list[int] = []
    builder_rounds_list: list[int] = []
    report_repairs_list: list[int] = []
    counts_unknown = 0
    for r in arm_rows:
        src = _effective_source(r)
        rc = src.get("run_counts")
        if not isinstance(rc, dict):
            rc = run_counts(src.get("usage"))
        mc = rc.get("model_calls")
        if isinstance(mc, int) and not isinstance(mc, bool):
            model_calls_list.append(mc)
            builder_rounds_list.append(int(rc.get("builder_rounds") or 0))
            report_repairs_list.append(int(rc.get("report_repairs") or 0))
        else:
            counts_unknown += 1
    provider_calls = sum(model_calls_list) if model_calls_list else None
    builder_rounds = sum(builder_rounds_list) if builder_rounds_list else None
    report_repairs = sum(report_repairs_list) if report_repairs_list else None
    versions = sorted({str(r["version_sha256"]) for r in arm_rows if r.get("version_sha256")})
    timing = sc["timing"]
    return {
        "cohort": cohort_name,
        "version_sha256": versions[0] if len(versions) == 1 else (versions or None),
        "n": len(arm_rows),
        "attempts": len(arm_rows),
        "verified_deliveries": sc["verified_deliveries"],
        "outcomes": sc["outcomes"],
        "stop_reasons": sc["stop_reasons"],
        "provider_calls": provider_calls,
        "provider_calls_unknown": counts_unknown,
        "builder_rounds": builder_rounds,
        "report_repairs": report_repairs,
        "repair_rounds": {
            "builder_rounds": builder_rounds,
            "report_repairs": report_repairs,
            "unknown_attempts": counts_unknown,
        },
        "counts_unknown_attempts": counts_unknown,
        "wall_seconds": timing["wall_seconds"],
        "wall_unknown_attempts": timing["wall_unknown"],
        "wall_seconds_per_verified_delivery": timing["wall_seconds_per_verified_delivery"],
        "wall_lower_bound": timing["wall_lower_bound"],
        "active_seconds": timing["active_seconds"],
        "active_unknown_attempts": timing["active_unknown"],
        "human_wait_seconds": timing["human_wait_seconds"],
        "human_wait_unknown_attempts": timing["human_wait_unknown"],
        "spend": sc["spend"],
    }


def _compare_per_case_setting(
    shared_cases: list[str],
    base_by_case: dict[str, list[dict]],
    cand_by_case: dict[str, list[dict]],
    keys: list[str],
    getter,
    heading: str,
) -> list[str]:
    reasons: list[str] = []
    for key in keys:
        within_flagged = False
        case_diffs: list[tuple[str, str, str]] = []
        for cid in shared_cases:
            b_vals = {v for c in base_by_case[cid] if (v := getter(c, key)) is not None}
            c_vals = {v for c in cand_by_case[cid] if (v := getter(c, key)) is not None}
            for arm_label, vals in (("baseline", b_vals), ("candidate", c_vals)):
                if len(vals) > 1:
                    reasons.append(f"Not comparable: {heading} within {arm_label} ({key}: {_join_vals(vals)} on {cid})")
                    within_flagged = True
            if not within_flagged and b_vals and c_vals and b_vals != c_vals:
                case_diffs.append((cid, _join_vals(b_vals), _join_vals(c_vals)))
        if case_diffs and not within_flagged:
            pairs = {(bv, cv) for _, bv, cv in case_diffs}
            if len(case_diffs) == len(shared_cases) and len(pairs) == 1:
                bv, cv = next(iter(pairs))
                reasons.append(f"Not comparable: {heading} ({key}: {bv} vs {cv})")
            else:
                for cid, bv, cv in case_diffs:
                    reasons.append(f"Not comparable: {heading} ({key}: {bv} vs {cv} on {cid})")
    return reasons


def _paired_not_comparable(base_rows: list[dict], cand_rows: list[dict]) -> list[str]:
    reasons: list[str] = []
    if not base_rows:
        reasons.append("Not comparable: empty cohort (baseline has 0 attempts)")
    if not cand_rows:
        reasons.append("Not comparable: empty cohort (candidate has 0 attempts)")
    if reasons:
        return reasons

    for arm_label, arm_rows in (("baseline", base_rows), ("candidate", cand_rows)):
        vers = sorted({str(r["version_sha256"]) for r in arm_rows if r.get("version_sha256")})
        if len(vers) > 1:
            reasons.append(f"Not comparable: multiple versions within {arm_label} ({', '.join(vers)})")

    b_cases = {str(r["case_id"]) for r in base_rows if r.get("case_id")}
    c_cases = {str(r["case_id"]) for r in cand_rows if r.get("case_id")}
    if b_cases != c_cases:
        parts = []
        if b_cases - c_cases:
            parts.append(f"baseline only: {', '.join(sorted(b_cases - c_cases))}")
        if c_cases - b_cases:
            parts.append(f"candidate only: {', '.join(sorted(c_cases - b_cases))}")
        reasons.append(f"Not comparable: tasks differ ({'; '.join(parts)})")

    shared = sorted(b_cases & c_cases)
    for cid in shared:
        b_shas = {str(r["case_sha256"]) for r in base_rows if r.get("case_id") == cid and r.get("case_sha256")}
        c_shas = {str(r["case_sha256"]) for r in cand_rows if r.get("case_id") == cid and r.get("case_sha256")}
        if b_shas and c_shas and b_shas != c_shas:
            reasons.append(f"Not comparable: tasks differ ({cid}: case content differs)")

    base_cfgs = [_row_config(r) for r in base_rows]
    cand_cfgs = [_row_config(r) for r in cand_rows]

    b_hosts = {str(c["host"]) for c in base_cfgs if c["host"]}
    c_hosts = {str(c["host"]) for c in cand_cfgs if c["host"]}
    if b_hosts and c_hosts and b_hosts != c_hosts:
        reasons.append(f"Not comparable: host differs ({_join_vals(b_hosts)} vs {_join_vals(c_hosts)})")

    tc_keys = sorted({k for c in (*base_cfgs, *cand_cfgs) for k in c["toolchain"] if k != "go_selection"})
    for key in tc_keys:
        b_tc = {c["toolchain"][key] for c in base_cfgs if key in c["toolchain"] and c["toolchain"][key] is not None}
        c_tc = {c["toolchain"][key] for c in cand_cfgs if key in c["toolchain"] and c["toolchain"][key] is not None}
        if b_tc and c_tc and b_tc != c_tc:
            reasons.append(f"Not comparable: toolchain differs ({key}: {_join_vals(b_tc)} vs {_join_vals(c_tc)})")

    for field, label in (
        ("arm", "execution arm"),
        ("execution_kind", "execution kind"),
        ("plan_approval", "plan approval"),
    ):
        b_vals = {c[field] for c in base_cfgs if c[field] is not None}
        c_vals = {c[field] for c in cand_cfgs if c[field] is not None}
        if b_vals and c_vals and b_vals != c_vals:
            reasons.append(f"Not comparable: {label} differs ({_join_vals(b_vals)} vs {_join_vals(c_vals)})")

    for arm_label, cfgs in (("baseline", base_cfgs), ("candidate", cand_cfgs)):
        unobs_fields: list[str] = []
        unobs_rows = 0
        for c in cfgs:
            row_missing = []
            if c["routes"] == "not observed":
                row_missing.append("routes")
            if c["launches"] == "not observed":
                row_missing.append("launches")
            if c["limits"].get("max_cost_usd") == "not observed":
                row_missing.append("max_cost_usd")
            if row_missing:
                unobs_rows += 1
                for item in row_missing:
                    if item not in unobs_fields:
                        unobs_fields.append(item)
        if unobs_rows:
            reasons.append(
                f"Not comparable: configuration not observed ({arm_label}: {', '.join(unobs_fields)} on {unobs_rows} of {len(cfgs)} attempts)"
            )

    if not shared:
        shared = ["*"]
        base_by_case = {"*": base_cfgs}
        cand_by_case = {"*": cand_cfgs}
    else:
        base_by_case = {cid: [c for c in base_cfgs if str(c["case_id"]) == cid] for cid in shared}
        cand_by_case = {cid: [c for c in cand_cfgs if str(c["case_id"]) == cid] for cid in shared}

    roles = sorted({role for c in (*base_cfgs, *cand_cfgs) if isinstance(c["routes"], dict) for role in c["routes"]})
    reasons.extend(
        _compare_per_case_setting(
            shared,
            base_by_case,
            cand_by_case,
            roles,
            lambda c, r: (c["routes"].get(r) or {}).get("model") if isinstance(c["routes"], dict) else None,
            "role models differ",
        )
    )
    reasons.extend(
        _compare_per_case_setting(
            shared,
            base_by_case,
            cand_by_case,
            roles,
            lambda c, r: (c["routes"].get(r) or {}).get("provider") if isinstance(c["routes"], dict) else None,
            "providers differ",
        )
    )
    reasons.extend(
        _compare_per_case_setting(
            shared,
            base_by_case,
            cand_by_case,
            roles,
            lambda c, r: (c["routes"].get(r) or {}).get("reasoning_effort") if isinstance(c["routes"], dict) else None,
            "efforts differ",
        )
    )

    opt_model_keys = sorted(
        {
            k[: -len("-model")]
            for c in (*base_cfgs, *cand_cfgs)
            for k in c["options"]
            if k.endswith("-model") and k[: -len("-model")] not in roles
        }
    )
    reasons.extend(
        _compare_per_case_setting(
            shared,
            base_by_case,
            cand_by_case,
            opt_model_keys,
            lambda c, r: c["options"].get(f"{r}-model"),
            "role models differ",
        )
    )
    opt_effort_keys = sorted(
        {
            k[: -len("-reasoning-effort")] if k != "reasoning-effort" else "default"
            for c in (*base_cfgs, *cand_cfgs)
            for k in c["options"]
            if (k == "reasoning-effort" or k.endswith("-reasoning-effort"))
            and (k == "reasoning-effort" or k[: -len("-reasoning-effort")] not in roles)
        }
    )
    reasons.extend(
        _compare_per_case_setting(
            shared,
            base_by_case,
            cand_by_case,
            opt_effort_keys,
            lambda c, r: c["options"].get("reasoning-effort" if r == "default" else f"{r}-reasoning-effort"),
            "efforts differ",
        )
    )

    stages = sorted(
        {stage for c in (*base_cfgs, *cand_cfgs) if isinstance(c["launches"], dict) for stage in c["launches"]}
    )
    reasons.extend(
        _compare_per_case_setting(
            shared,
            base_by_case,
            cand_by_case,
            [f"{s} launched" for s in stages],
            lambda c, key: (
                ", ".join((c["launches"].get(key[: -len(" launched")]) or {}).get("models") or []) or None
                if isinstance(c["launches"], dict)
                else None
            ),
            "role models differ",
        )
    )
    reasons.extend(
        _compare_per_case_setting(
            shared,
            base_by_case,
            cand_by_case,
            [f"{s} launched" for s in stages],
            lambda c, key: (
                ", ".join((c["launches"].get(key[: -len(" launched")]) or {}).get("efforts") or []) or None
                if isinstance(c["launches"], dict)
                else None
            ),
            "efforts differ",
        )
    )

    limit_keys = ["timeout", "oracle_timeout", "max_iterations", "max_planning_calls", "max_cost_usd"]

    def _limit_val(c: dict, key: str):
        if key not in c["limits"]:
            return None
        val = c["limits"][key]
        if val == "not observed":
            return None
        return "null" if val is None else str(val)

    reasons.extend(
        _compare_per_case_setting(shared, base_by_case, cand_by_case, limit_keys, _limit_val, "limits differ")
    )
    return reasons


def paired(
    baseline: list[dict],
    candidate: list[dict],
    *,
    baseline_name: str = "baseline",
    candidate_name: str = "candidate",
) -> dict:
    """Paired side-by-side summary of baseline and candidate cohorts with configuration checks."""
    base_sorted = sorted(baseline, key=lambda r: (str(r.get("case_id") or ""), str(r.get("id") or "")))
    cand_sorted = sorted(candidate, key=lambda r: (str(r.get("case_id") or ""), str(r.get("id") or "")))
    not_comparable = _paired_not_comparable(base_sorted, cand_sorted)
    return {
        "comparable": not not_comparable,
        "not_comparable": not_comparable,
        "baseline": _paired_arm(baseline_name, base_sorted)
        if base_sorted
        else {"cohort": baseline_name, "n": 0, "attempts": 0, "verified_deliveries": 0},
        "candidate": _paired_arm(candidate_name, cand_sorted)
        if cand_sorted
        else {"cohort": candidate_name, "n": 0, "attempts": 0, "verified_deliveries": 0},
    }


def _fmt_count_with_unknown(val: int | None, unknown: int) -> str:
    if val is None:
        return "unknown"
    return f"{val} ({unknown} unknown)" if unknown else str(val)


def _fmt_sec_with_unknown(val: float | None, unknown: int) -> str:
    if val is None:
        return "unknown"
    return f"{val:.1f}s ({unknown} unknown)" if unknown else f"{val:.1f}s"


def format_paired_markdown(report: dict) -> str:
    """Render a paired baseline vs candidate benchmark report in Markdown."""
    lines = ["# Arena Paired Benchmark Report", ""]
    for item in report.get("not_comparable") or []:
        lines.append(item)
    if report.get("not_comparable"):
        lines.append("")
    lines.extend(
        [
            "| Arm | Cohort | n | Verified | Stopped/Failed/Error/Running | Provider Calls | Repair Rounds (Builder / Report) | Wall Time | Wall / Verified Delivery | Human Wait | Known Spend | Cost / Verified Delivery |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for arm_name in ("baseline", "candidate"):
        arm = report.get(arm_name) or {}
        outcomes = arm.get("outcomes") or {}
        sfer = (
            f"{outcomes.get('STOPPED', 0)}/{outcomes.get('FAIL', 0)}/"
            f"{outcomes.get('ERROR', 0)}/{outcomes.get('RUNNING', 0)}"
        )
        unk_counts = int(arm.get("counts_unknown_attempts") or 0)
        calls_col = _fmt_count_with_unknown(arm.get("provider_calls"), unk_counts)
        br = arm.get("builder_rounds")
        rr = arm.get("report_repairs")
        if br is None and rr is None:
            repairs_col = "unknown"
        else:
            repairs_col = f"{br or 0} / {rr or 0}" + (f" ({unk_counts} unknown)" if unk_counts else "")
        wall_col = _fmt_sec_with_unknown(arm.get("wall_seconds"), int(arm.get("wall_unknown_attempts") or 0))
        wall_per = arm.get("wall_seconds_per_verified_delivery")
        verified = int(arm.get("verified_deliveries") or 0)
        if isinstance(wall_per, (int, float)):
            wall_per_col = f"{wall_per:.1f}s (lower bound)" if arm.get("wall_lower_bound") else f"{wall_per:.1f}s"
        elif verified == 0:
            wall_per_col = "undefined (no verified deliveries)"
        else:
            wall_per_col = "unknown"
        wait_col = _fmt_sec_with_unknown(
            arm.get("human_wait_seconds"), int(arm.get("human_wait_unknown_attempts") or 0)
        )
        spend = arm.get("spend") or {}
        known_val = spend.get("known_usd")
        unk_spend = int(spend.get("unknown_attempts") or 0)
        if isinstance(known_val, (int, float)):
            spend_col = f"${known_val:.2f} ({unk_spend} partial/unknown)" if unk_spend else f"${known_val:.2f}"
        else:
            spend_col = "unknown"
        cost_del_col = _format_cost_per_delivery(spend) if spend else "undefined"
        lines.append(
            f"| {arm_name} | {arm.get('cohort', arm_name)} | {arm.get('n', 0)} | {verified} | {sfer} | "
            f"{calls_col} | {repairs_col} | {wall_col} | {wall_per_col} | {wait_col} | {spend_col} | {cost_del_col} |"
        )
    lines.append("")
    return "\n".join(lines)
