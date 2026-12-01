"""A plan that replays a command as a passing check while its own words say the command fails (2026-12-01).

The runner replays every command a plan names in a check row (a criterion's verification_method, a task's
validation_plan step) as a check that must exit 0 (verification_plan.EXPECTED_FAILURE_RULE). A fast-lane plan
in the stage ablation (bugfix-go-interval-boundary, arm B) said in criterion C6 that ``go run ./cmd/contains 10
20 20`` "prints false to stdout and exits 1", and listed the same bare command as its task's validation_plan
step. The Plan Reviewer, which might have caught it, does not run on a fast-lane first draft. The fix was right,
but every review was refused because the step exited 1, three Resolver tasks repeated the bare step, and the run
paused: an approved check that expects a failure has no repair route (autocode_planned_check_rework).

The contradiction is in the plan's own text, so it is found where the plan is written, before approval: each
command a check row replays bare is looked up in the plan's rows, and a clause right after it that gives a
nonzero exit status ("exits 1", "expects exit 2", "and assert exit 1", "exits nonzero") refuses the plan back to
its author with the rule. A clause that describes the original code ("the original code", "before the fix",
"on base") is not read, since that is the behavior the change removes.

Pure: imports only the plan's command reader and writes no state.
"""

from __future__ import annotations

import re

try:
    from . import autocode_verification_plan as verification_plan
except ImportError:
    import autocode_verification_plan as verification_plan

# Where a statement about one command ends: a clause or sentence break, or the start of another command.
CLAUSE_END = re.compile(r"[;\n]|\.(?:\s|$)|,\s*(?:and\s+|then\s+|while\s+)?(?:`|\b(?:run|go|python|npm|node)\b)")
NONZERO = re.compile(
    r"\bexit(?:s|ed|ing)?\b(?:\s+(?:with|code|status|of|=|:))*\s*(?P<code>[1-9]\d{0,2}\b|non-?zero\b)",
    re.IGNORECASE,
)
# A clause about the code before the change states the bug, not what the check must show.
ORIGINAL = re.compile(
    r"\b(?:original|originally|base|baseline|before\s+the\s+(?:fix|change)|currently|today|unfixed|buggy|old)\b",
    re.IGNORECASE,
)
WINDOW = 160


def _clauses(command: str, text: str):
    """The clause right after each occurrence of ``command`` in ``text``, backticks read as plain text."""
    plain = text.replace("`", "")
    start = 0
    while (found := plain.find(command, start)) >= 0:
        start = found + len(command)
        follows = plain[start : start + 1]
        if follows and (follows.isalnum() or follows in "._-/"):
            continue  # a longer command or argument (``10 20 200`` for ``10 20 20``)
        clause = plain[start : start + WINDOW]
        end = CLAUSE_END.search(clause)
        yield clause[: end.start()] if end else clause


def conflicts(steps, statements) -> list[str]:
    """One line for each bare command a check row replays whose plan says it exits nonzero.

    ``steps`` are the (where, text) rows whose commands are replayed as checks that must exit 0;
    ``statements`` are every (where, text) row of the plan that may say how a command exits, steps included.
    """
    found: dict[str, str] = {}
    for where, text in steps:
        try:
            replayed = verification_plan.commands(str(text))
        except ValueError:  # a malformed exit declaration is refused where commands are checked
            continue
        for command in replayed:
            if command in found or not command.strip():
                continue
            for said_where, said in statements:
                clause = next(
                    (
                        clause
                        for clause in _clauses(command, str(said))
                        if NONZERO.search(clause) and not ORIGINAL.search(clause)
                    ),
                    None,
                )
                if clause is not None:
                    code = NONZERO.search(clause)["code"]  # type: ignore[index]
                    found[command] = (
                        f"{where} replays `{command}` as a check that must exit 0, but {said_where} says it "
                        f'exits {code} ("{command}{clause.rstrip()}")'
                    )
                    break
    return list(found.values())


def refusal(steps, statements) -> str | None:
    """The refusal for a plan with such commands, every one at once, with the rule; None when it has none."""
    lines = conflicts(steps, statements)
    if not lines:
        return None
    return "; ".join(lines) + ". " + verification_plan.EXPECTED_FAILURE_RULE


def contract_rows(body) -> tuple[list, list]:
    """A draft contract's replayed rows and every row that may say how a command exits."""
    body = body if isinstance(body, dict) else {}
    criteria = [row for row in body.get("acceptance_criteria") or [] if isinstance(row, dict)]
    methods = [
        (f"Acceptance criterion {row.get('id')}'s verification_method", row.get("verification_method") or "")
        for row in criteria
    ]
    steps, requirements = verification_plan.task_rows(body.get("initial_task"), "initial_task")
    said = [(f"acceptance criterion {row.get('id')}", row.get("criterion") or "") for row in criteria]
    return methods + steps, said + methods + steps + requirements
