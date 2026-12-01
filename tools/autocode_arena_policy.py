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
    return "STOPPED" if status == "WAITING_FOR_USER" or status.startswith(("PAUSED", "AWAITING")) else "FAIL"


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
        group = [r for r in enriched if r.get("cohort") == cohort]
        total = len(group)
        passes = sum(1 for r in group if r.get("verdict") == "PASS")
        silent_escapes = sum(1 for r in group if r.get("verdict") == "FALSE_COMPLETE")
        costs = [c for c in (_row_cost_usd(r) for r in group) if c is not None]
        total_cost = round(sum(costs), 6) if costs else None
        cost_per_fix = round(total_cost / passes, 6) if (total_cost is not None and passes > 0) else None
        interventions = [float(r.get("intervention_seconds") or 0.0) for r in group]
        total_intervention_min = round(sum(interventions) / 60.0, 3) if group else 0.0
        avg_intervention_min = round(total_intervention_min / total, 3) if total else None

        catch_stages: dict[str, int] = {}
        bloat_values: list[float] = []
        verified_bloat_values: list[float] = []
        overlap_matched = 0
        overlap_total = 0
        for r in group:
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
                case_rows.append(
                    {
                        "case_id": r["case_id"],
                        "cohort": cohort,
                        "verdict": r.get("verdict"),
                        "elapsed_seconds": round(float(r.get("elapsed_seconds") or 0.0), 1),
                        "cost_usd": _row_cost_usd(r),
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
                "passes": passes,
                "silent_escapes": silent_escapes,
                "holdout_pass_at_1": round(passes / total, 4) if total else None,
                "silent_escape_rate": round(silent_escapes / total, 4) if total else None,
                "upstream_catch_stages": catch_stages,
                "total_cost_usd": total_cost,
                "cost_per_verified_fix_usd": cost_per_fix,
                "total_intervention_minutes": total_intervention_min,
                "avg_intervention_minutes": avg_intervention_min,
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


def format_scorecard_markdown(report: dict) -> str:
    """Render a BENCHMARK.md scorecard table (with Maintainer Bloat & Overlap when available)."""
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
        cost_str = (
            f"${row['cost_per_verified_fix_usd']:.2f}" if row.get("cost_per_verified_fix_usd") is not None else "N/A"
        )
        interv = (
            f"{row['total_intervention_minutes']:.2f} ({row['avg_intervention_minutes']:.2f}/run)"
            if row.get("avg_intervention_minutes") is not None
            else "0.00"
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
            cost_col = f"${cost_val:.2f}" if isinstance(cost_val, (int, float)) else "N/A"
            rt_col = f"{cr.get('elapsed_seconds', 0.0):.1f}s"
            lines.append(
                f"| `{cr['case_id']}` | {cr['cohort']} | {cr.get('verdict')} | {files_col} | {loc_col} | {cost_col} | {rt_col} |"
            )

    lines.append("")
    return "\n".join(lines)
