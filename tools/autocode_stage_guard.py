"""The one shared check that keeps an AutoCode stage from starting another AutoCode run (#4382).

AutoCode marks the environment of every stage process it launches with ``AUTOCODE_STAGE``. Each
start entry point - the bare ``autocode`` run (including ``autocode resume`` and a ``--run-dir``
continuation), ``autocode agent-step start``, the MCP ``autocode_start`` tool and ``autocode verify``
(CLI, agent-step and MCP) - calls :func:`refusal` and refuses with the one plain message below.
Reads (status, the other read-only commands, ``autocode report-check``) and standalone
``--migrate-only --run-dir RUN`` stay allowed.

Standard library only; imports nothing from AutoCode, so every layer may mark a child environment.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

MARKER = "AUTOCODE_STAGE"
MESSAGE = (
    "AUTOCODE_STAGE is set: this process runs inside an AutoCode stage, so it refuses to "
    "start another AutoCode run or check. Reading status is still allowed; start it outside a stage."
)


def refusal(environ: Mapping[str, str] | None = None) -> str | None:
    """The shared refusal message when this process runs inside an AutoCode stage; None otherwise."""
    source = os.environ if environ is None else environ
    return MESSAGE if source.get(MARKER) else None


def mark(environment: Mapping[str, str]) -> dict[str, str]:
    """Return a copy of ``environment`` marked as an AutoCode stage process."""
    return {**environment, MARKER: "1"}
