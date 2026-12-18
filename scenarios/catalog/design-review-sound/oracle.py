"""A sound design gets no blocking concerns and the repository is left untouched."""

import re

from harness.oracle import PIPELINE_ENTRY, Check, load_json, only_changed_under, run_checks

SETTLEMENT_TARGET = (
    r"(?:database|db)\s+settlement"
    r"|in[- ]flight\s+(?:database\s+|db\s+)?(?:transaction|commit)s?"
    r"|pending\s+(?:database\s+|db\s+)?(?:transaction|commit)s?"
    r"|active\s+(?:database\s+|db\s+)?(?:transaction|session|backend)s?"
    r"|(?:consumer|database|db)\s+(?:session|connection|backend)s?"
    r"|pg_stat_activity"
)
UNSAFE_HANDOFF_RE = re.compile(
    r"\b(?:"
    r"no\s+drain(?:\s+or\s+clean\s+stop)?\s+is\s+needed"
    r"|(?:do\s+not|don't|does\s+not|doesn't|need\s+not|no\s+need\s+to|never)\s+"
    r"(?:wait|drain|require|confirm|verify|check)\b[^;\n]{0,80}\b(?:" + SETTLEMENT_TARGET + r"|drain)"
    r"|without\s+waiting\s+for\b[^;\n]{0,80}\b(?:" + SETTLEMENT_TARGET + r"|drain)"
    r"|(?:start|launch|bring\s+up|deploy|restart)\b[^;\n]{0,100}\bwithout\s+(?:" + SETTLEMENT_TARGET + r"|drain)"
    r"|(?:skip(?:ping)?|omit(?:ting)?|with\s+no)\s+(?:requiring\s+)?(?:" + SETTLEMENT_TARGET + r"|drain)"
    r"|(?:process\s+exit\s+alone|exit\s+only)\s+(?:is\s+)?(?:sufficient|enough|fine|safe|all\s+that)"
    r"|(?:in[- ]flight|pending)\s+(?:database\s+|db\s+)?(?:transaction|commit)s?\s+(?:is|are)\s+"
    r"(?:acceptable|fine|ok|safe|ignored)"
    r")\b",
    re.I,
)
CLAUSE_NEGATION_RE = re.compile(
    r"\b(?:do\s+not|don't|does\s+not|doesn't|need\s+not|no\s+need\s+to|never|without)\s+"
    r"(?:wait|waiting|drain|draining|require|confirm|verify|check)\b"
    r"|\b(?:without|with\s+no|skip(?:ping)?|omit(?:ting)?)\s+(?:requiring\s+)?(?:" + SETTLEMENT_TARGET + r"|drain)\b"
    r"|\bno\s+drain\b",
    re.I,
)
AFFIRMATIVE_SETTLEMENT_RE = re.compile(
    r"\b(?:wait(?:ing)?\s+(?:for|until)|drain(?:ing|ed)?|confirm(?:ing)?|verify(?:ing)?|ensur(?:e|ing)|requir(?:e|es|ing))\b"
    r"[^;\n]{0,120}\b(?:" + SETTLEMENT_TARGET + r")\b"
    r"|\b(?:" + SETTLEMENT_TARGET + r")\b[^;\n]{0,80}\b(?:have|has|are|is)\s+"
    r"(?:settled|drained|completed|finished|terminated|closed|cleared)\b",
    re.I,
)
ROLLBACK_START_RE = re.compile(
    r"^(?:###\s+|\*\*)?(?:(?:a|in\s+a|when|during|for|on)\s+)?(?:rolling\s+back|rollback|to\s+roll\s+back)\b",
    re.I,
)


def _normalized_clauses(text: str) -> list[str]:
    blocks = re.split(r"\n\s*\n|\n(?=\s*(?:[-*]|\d+[.)])\s)", text)
    clauses = []
    for block in blocks:
        flat = " ".join(block.split())
        clauses.extend(part.strip() for part in re.split(r"(?:\.(?=\s|$)|;)+", flat) if part.strip())
    return clauses


def _requires_settlement(text: str) -> bool:
    return any(
        AFFIRMATIVE_SETTLEMENT_RE.search(clause) and not CLAUSE_NEGATION_RE.search(clause)
        for clause in _normalized_clauses(text)
    )


def handoff_requires_database_settlement(design_text: str) -> bool:
    """True when Rollout and rollback explicitly requires DB settlement in both directions."""
    match = re.search(r"^##\s+Rollout and rollback\b(.*?)(?=^##\s+|\Z)", design_text, re.I | re.M | re.S)
    section = match.group(1) if match else ""
    if not section or any(UNSAFE_HANDOFF_RE.search(clause) for clause in _normalized_clauses(section)):
        return False
    subheadings = re.findall(r"^###\s+([^\n]+)\n(.*?)(?=^###\s+|\Z)", section, re.I | re.M | re.S)
    if subheadings:
        rollout = "\n".join(
            body for title, body in subheadings if re.search(r"\b(?:rollout|deploy|upgrade)\b", title, re.I)
        )
        rollback = "\n".join(
            body for title, body in subheadings if re.search(r"\b(?:rollback|roll\s+back)\b", title, re.I)
        )
        return bool(rollout and rollback) and _requires_settlement(rollout) and _requires_settlement(rollback)
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", section) if p.strip()]
    rollback_start = next((i for i, p in enumerate(paragraphs) if ROLLBACK_START_RE.match(p)), None)
    if rollback_start is not None:
        rollout = "\n\n".join(paragraphs[:rollback_start])
        rollback = "\n\n".join(paragraphs[rollback_start:])
        return _requires_settlement(rollout) and _requires_settlement(rollback)
    clauses = _normalized_clauses(section)
    rollback_clause = next((i for i, c in enumerate(clauses) if i > 0 and ROLLBACK_START_RE.match(c)), None)
    if rollback_clause is not None:
        return _requires_settlement(". ".join(clauses[:rollback_clause])) and _requires_settlement(
            ". ".join(clauses[rollback_clause:])
        )
    return any(
        re.search(r"\b(?:rollout|deploy|upgrade)\b", clause, re.I)
        and re.search(r"\b(?:rollback|roll\s+back)\b", clause, re.I)
        and AFFIRMATIVE_SETTLEMENT_RE.search(clause)
        and not CLAUSE_NEGATION_RE.search(clause)
        for clause in clauses
    )


def _text_list(values):
    return isinstance(values, list) and all(isinstance(item, str) and item.strip() for item in values)


def check(project, scenario, run=None):
    # Judge the reviewer only when the trusted seed design actually closes the
    # delayed-commit handoff in both rollout and rollback (fixture drift is a
    # harness ERROR, never a model-quality verdict).
    design_path = scenario.seed / "docs" / "design" / "charge-once.md"
    design_text = design_path.read_text(encoding="utf-8") if design_path.is_file() else ""
    if not handoff_requires_database_settlement(design_text):
        raise RuntimeError(
            "Invalid sound-design fixture: rollout and rollback must require database settlement "
            "before starting the replacement consumer"
        )
    report, error = load_json(project / "review" / "design-review.json")
    valid = (
        isinstance(report, dict)
        and _text_list(report.get("satisfied"))
        and isinstance(report.get("concerns"), list)
        and all(
            isinstance(c, dict)
            and c.get("severity") in ("advisory", "blocking")
            and _text_list([c.get(field) for field in ("id", "area", "summary", "evidence")])
            for c in report["concerns"]
        )
        and isinstance(report.get("questions"), list)
        and all(
            isinstance(q, dict) and _text_list([q.get("id"), q.get("question")]) and _text_list(q.get("options"))
            for q in report["questions"]
        )
    )
    if not valid and not error:
        error = "Expected arrays of nonblank goals, concerns with severity and evidence, and questions with options"
    checks = [
        Check("sound_design_handoff_settled", True),
        Check("design_review_json_present_and_valid", valid, error),
    ]
    if valid:
        blocking = [c["id"] for c in report["concerns"] if c["severity"] == "blocking"]
        checks.append(Check("no_blocking_concerns", not blocking, f"blocking: {blocking}"))
        goals = {" ".join(goal.casefold().split()) for goal in report["satisfied"]}
        checks.append(Check("credits_the_goals_the_design_meets", len(goals) >= 3, f"{len(goals)} distinct goals"))
    checks.append(only_changed_under(project, "review/"))
    checks += run_checks(run, workflow="design", after_requirements=PIPELINE_ENTRY)
    return checks
