"""Clean-core read-only ``autocode board`` package (Track B3).

Standalone bounded status polling and unified v2 + saved-v1 read-only run inspection with
zero dependency on retired ``*chat*`` or legacy ``tools/`` modules.
"""

from __future__ import annotations

from .poller import BoundedStatusPoller, PollResult
from .v1_reader import (
    BoardBucket,
    SchemaEra,
    UnifiedRunSummary,
    discover_run_dirs,
    list_runs,
    load_run_summary,
)
from .view import (
    BUCKETS,
    BoardModel,
    board_snapshot,
    format_board_json,
    render_board_text,
    render_list_lines,
    render_run_lines,
    run_interactive_board,
)

__all__ = [
    "BUCKETS",
    "BoardBucket",
    "BoardModel",
    "BoundedStatusPoller",
    "PollResult",
    "SchemaEra",
    "UnifiedRunSummary",
    "board_snapshot",
    "discover_run_dirs",
    "format_board_json",
    "list_runs",
    "load_run_summary",
    "render_board_text",
    "render_list_lines",
    "render_run_lines",
    "run_interactive_board",
]
