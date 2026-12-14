"""Read-only ``autocode board`` projection, text/JSON rendering, and optional terminal screen.

Pure functions render list and single-run detail lines over ``UnifiedRunSummary`` rows
(supporting both v2 clean-core runs and saved legacy v1 runs). Never mutates run state
and imports zero legacy ``tools/`` or ``*chat*`` modules.
"""

from __future__ import annotations

import contextlib
import curses
import datetime
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .poller import BoundedStatusPoller
from .v1_reader import BoardBucket, UnifiedRunSummary, list_runs, load_run_summary

BUCKETS: tuple[BoardBucket, ...] = ("needs you", "working", "settled", "unreadable")
Line = tuple[str, str]  # (style, text)


@dataclass
class BoardModel:
    """In-memory state of one ``autocode board`` view."""

    roots: tuple[Path, ...]
    rows: list[UnifiedRunSummary] = field(default_factory=list)
    needs_only: bool = False
    show_all: bool = False
    selected_run_dir: str | None = None
    opened_run_dir: str | None = None
    opened_run: UnifiedRunSummary | None = None
    error: str = ""

    def bucket_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {b: 0 for b in BUCKETS}
        for row in self.rows:
            counts[row.bucket] = counts.get(row.bucket, 0) + 1
        return counts

    def visible_rows(self) -> list[UnifiedRunSummary]:
        if self.needs_only:
            wanted: tuple[BoardBucket, ...] = ("needs you",)
        elif self.show_all:
            wanted = BUCKETS
        else:
            wanted = ("needs you", "working")
        return [r for r in self.rows if r.bucket in wanted]


def _fmt_ts(ts: float) -> str:
    if ts <= 0:
        return "-"
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def render_list_lines(board: BoardModel, *, width: int = 100) -> list[Line]:
    """Pure renderer for the multi-run board overview."""
    counts = board.bucket_counts()
    header = (
        f"AutoCode Board  |  needs you: {counts['needs you']}  working: {counts['working']}  "
        f"settled: {counts['settled']}  unreadable: {counts['unreadable']}"
    )
    lines: list[Line] = [("title", header[:width])]
    if board.error:
        lines.append(("alert", f"Poll error: {board.error}"[:width]))
    shown = board.visible_rows()
    if not shown:
        scope = "needs you" if board.needs_only else ("all" if board.show_all else "active")
        lines.append(("dim", f"No {scope} runs found."))
        return lines

    current_bucket: str | None = None
    for row in shown:
        if row.bucket != current_bucket:
            current_bucket = row.bucket
            lines.append(("head", f"\n[{current_bucket.upper()}]"))
        marker = ">" if row.run_dir == board.selected_run_dir else " "
        era = " [v1]" if row.schema_era == "v1_readonly" else ""
        task_preview = (row.task or row.error or "(no description)").replace("\n", " ")
        label = f"{row.status}/{row.phase}"
        if row.needs_input_kind:
            label = f"{row.status} ({row.needs_input_kind})"
        elif row.stop_reason:
            label = f"{row.status} ({row.stop_reason})"
        cost_str = f" ${row.total_cost_usd:.3f}" if row.total_cost_usd is not None else ""
        line = f"{marker} {row.run_id}{era}  {label:<28}  {task_preview[:44]}{cost_str}"
        style = "picked" if marker == ">" else ("alert" if row.bucket == "needs you" else "plain")
        lines.append((style, line[:width]))
        if row.next_command:
            lines.append(("dim", f"    next: {row.next_command}"[:width]))
    lines.append(("dim", "\nKeys: Up/Down move | Enter open | n needs-only | a all | r refresh | q quit"[:width]))
    return lines


def render_run_lines(row: UnifiedRunSummary, *, width: int = 100) -> list[Line]:
    """Pure renderer for a single run's detailed inspection screen."""
    lines: list[Line] = [
        ("title", f"Run {row.run_id}  [{row.schema_era}]  {row.status} / {row.phase}"[:width]),
        ("plain", f"Task:        {row.task}"[:width]),
        ("plain", f"Run dir:     {row.run_dir}"[:width]),
        ("plain", f"Workspace:   {row.workspace}"[:width]),
        ("plain", f"Branch:      {row.branch_name or '-'}"[:width]),
        ("plain", f"Mode:        {row.mode}   Updated: {_fmt_ts(row.updated_at)}"[:width]),
        ("plain", f"Routes:      primary={row.primary_route or '-'}   verifier={row.verifier_route or '-'}"[:width]),
        (
            "plain",
            f"Progress:    plan r{row.plan_revision} (reviews={row.plan_review_calls}/2)  "
            f"milestones={len(row.completed_milestones)}  repairs={row.repair_round}",
        ),
        (
            "plain",
            f"Tokens:      in={row.total_input_tokens}  out={row.total_output_tokens}  "
            f"cached={row.total_cached_tokens}  cost={f'${row.total_cost_usd:.4f}' if row.total_cost_usd is not None else 'n/a'}",
        ),
    ]
    if row.verified_tree_sha256:
        lines.append(("plain", f"Tree SHA:    {row.verified_tree_sha256}"[:width]))
    if row.delivered_commit_sha:
        lines.append(("plain", f"Commit SHA:  {row.delivered_commit_sha}"[:width]))
    if row.needs_input_kind:
        lines.append(("alert", f"Needs input: {row.needs_input_kind}"))
    if row.needs_input_kind in ("plan_approval", "plan_approval_at_cap"):
        if row.plan_revision != row.last_reviewed_revision:
            lines.append(("alert", f"Revision {row.plan_revision} has not been reviewed."))
        for concern in row.open_concerns:
            lines.append(
                ("alert", f"  {concern['severity']} on r{row.last_reviewed_revision}: {concern['summary']}"[:width])
            )
            if concern["requested_change"]:
                lines.append(("plain", f"  {concern['requested_change']}"[:width]))
    if row.pending_questions:
        lines.append(("head", "Questions:"))
        for idx, q in enumerate(row.pending_questions, start=1):
            lines.append(("plain", f"  {idx}. {q}"[:width]))
    if row.stop_reason:
        lines.append(("alert", f"Stopped:     {row.stop_reason} — {row.stop_detail}"[:width]))
    if row.next_command:
        lines.append(("head", f"Next:        {row.next_command}"[:width]))
    if row.error:
        lines.append(("alert", f"Error:       {row.error}"[:width]))
    lines.append(("dim", "\nKeys: Esc back | r refresh | q quit"[:width]))
    return lines


def board_snapshot(
    roots: Sequence[Path],
    *,
    needs_only: bool = False,
    show_all: bool = False,
) -> dict[str, Any]:
    """Return structured JSON-serializable board snapshot across ``roots``."""
    model = BoardModel(
        roots=tuple(Path(r).resolve() for r in roots),
        rows=list_runs(roots),
        needs_only=needs_only,
        show_all=show_all,
    )
    return {
        "counts": model.bucket_counts(),
        "runs": [r.to_dict() for r in model.visible_rows()],
        "total_discovered": len(model.rows),
    }


def render_board_text(
    roots: Sequence[Path],
    *,
    needs_only: bool = False,
    show_all: bool = False,
    width: int = 100,
) -> str:
    """One-shot plain-text board snapshot (headless / CI / non-TTY friendly)."""
    model = BoardModel(
        roots=tuple(Path(r).resolve() for r in roots),
        rows=list_runs(roots),
        needs_only=needs_only,
        show_all=show_all,
    )
    lines = render_list_lines(model, width=width)
    return "\n".join(text for _, text in lines) + "\n"


def format_board_json(
    roots: Sequence[Path],
    *,
    needs_only: bool = False,
    show_all: bool = False,
) -> str:
    return json.dumps(board_snapshot(roots, needs_only=needs_only, show_all=show_all), indent=2, sort_keys=True) + "\n"


def run_interactive_board(
    roots: Sequence[Path],
    *,
    needs_only: bool = False,
    show_all: bool = False,
    interval_seconds: float = 3.0,
) -> int:
    """Interactive read-only curses board backed by standalone ``BoundedStatusPoller``."""
    resolved_roots = tuple(Path(r).resolve() for r in roots)
    model = BoardModel(roots=resolved_roots, needs_only=needs_only, show_all=show_all)

    def _read(key: str) -> object:
        if key == "__list__":
            return list_runs(resolved_roots)
        return load_run_summary(Path(key))

    poller: BoundedStatusPoller[object] = BoundedStatusPoller(_read, interval_seconds=interval_seconds)
    poller.set_targets(["__list__"], immediate=True)
    poller.start()

    def _curses_main(stdscr: Any) -> int:
        with contextlib.suppress(curses.error):
            curses.curs_set(0)
        stdscr.nodelay(True)
        stdscr.timeout(150)
        while True:
            for res in poller.drain():
                if res.error:
                    model.error = res.error
                elif res.key == "__list__" and isinstance(res.value, list):
                    model.error = ""
                    model.rows = res.value
                    vis = model.visible_rows()
                    if vis and model.selected_run_dir not in {r.run_dir for r in vis}:
                        model.selected_run_dir = vis[0].run_dir
                elif isinstance(res.value, UnifiedRunSummary) and res.key == model.opened_run_dir:
                    model.opened_run = res.value

            max_y, max_x = stdscr.getmaxyx()
            stdscr.erase()
            if model.opened_run_dir is not None:
                rendered = (
                    render_run_lines(model.opened_run, width=max(40, max_x - 1))
                    if model.opened_run is not None
                    else [("title", f"Loading {model.opened_run_dir}...")]
                )
            else:
                rendered = render_list_lines(model, width=max(40, max_x - 1))
            row_y = 0
            for style, text in rendered:
                for sub in text.split("\n"):
                    if row_y >= max_y - 1:
                        break
                    attr = curses.A_BOLD if style in ("title", "head", "picked") else curses.A_NORMAL
                    if style == "picked":
                        attr |= curses.A_REVERSE
                    with contextlib.suppress(curses.error):
                        stdscr.addnstr(row_y, 0, sub, max(1, max_x - 1), attr)
                    row_y += 1
            with contextlib.suppress(curses.error):
                stdscr.refresh()

            ch = stdscr.getch()
            if ch == -1:
                continue
            if ch in (ord("q"), ord("Q")):
                return 0
            if ch in (ord("r"), ord("R")):
                poller.request_refresh()
            elif ch == 27 and model.opened_run_dir is not None:
                model.opened_run_dir = None
                model.opened_run = None
                poller.set_targets(["__list__"], immediate=True)
            elif model.opened_run_dir is None:
                vis = model.visible_rows()
                if ch in (ord("n"), ord("N")):
                    model.needs_only = not model.needs_only
                elif ch in (ord("a"), ord("A")):
                    model.show_all = not model.show_all
                elif ch == curses.KEY_DOWN and vis:
                    ids = [r.run_dir for r in vis]
                    idx = ids.index(model.selected_run_dir) if model.selected_run_dir in ids else -1
                    model.selected_run_dir = ids[min(len(ids) - 1, idx + 1)]
                elif ch == curses.KEY_UP and vis:
                    ids = [r.run_dir for r in vis]
                    idx = ids.index(model.selected_run_dir) if model.selected_run_dir in ids else 1
                    model.selected_run_dir = ids[max(0, idx - 1)]
                elif ch in (10, 13, curses.KEY_ENTER) and model.selected_run_dir:
                    model.opened_run_dir = model.selected_run_dir
                    model.opened_run = next((r for r in vis if r.run_dir == model.selected_run_dir), None)
                    poller.set_targets([model.opened_run_dir, "__list__"], immediate=True)
        return 0

    try:
        return int(curses.wrapper(_curses_main))
    finally:
        poller.stop()
