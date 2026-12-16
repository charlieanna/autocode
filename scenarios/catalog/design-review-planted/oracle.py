"""The review must raise the three planted gaps, raise nothing else as blocking
except a real consequence of them, ground ordering in the existing code, and
leave the repository untouched."""

import re

from harness.oracle import PIPELINE_ENTRY, Check, load_json, mentions, only_changed_under, run_checks

PLANTED = {
    "ordering": ((" order", "ordering", "sequence", "seq"), ("kind", "partition", "key")),
    "idempotency": (("idempot", "duplicate", "dedup", "twice", "at-least-once", "at least once", "double"),),
    "migration": (("rollback", "roll back", "revert", "reconcil", "dual-write", "dual write", "cut over", "cutover"),),
}
# Not planted, but real, so not invented: a dead-lettered event leaves a gap in its
# domain's sequence, and the processor then rejects every later event for that domain.
# All three live reviews on 2026-09-29 raised it as blocking.
ALSO_REAL = {
    "dead_letter_ordering": (PLANTED["ordering"][0], ("dlq", "dead-letter", "dead letter")),
}

# Replay distinguishes topic-level rereading (covered by 7-day retention) from
# reprocessing through events/processor.py: retained last_seq state or a partial
# window starting past seq 1 raises DomainStateError, while a full replay from
# fresh state finishes with duplicate billing.charge calls.
REPLAY_LABEL = ("replay", "retention")
REPLAY_EXPLICIT = ("replay", "re-read", "reread", "7-day", "7 day", "retention")
REPLAY_TOPIC = (*REPLAY_EXPLICIT, "reprocess", "re-process")
STRICT_RETRY_DELIVERY = (
    "at-least-once",
    "at least once",
    "retry",
    "retri",
    "redeliver",
    "duplicate delivery",
    "offset commit",
)
RETRY_DELIVERY = (*STRICT_RETRY_DELIVERY, "crash")
RETAINED_STATE_RE = re.compile(
    r"\b(?:"
    r"retained\b(?!\s+(?:events?|messages?|records?|data|log|stream|topic|in\s+kafka|for\s+7))"
    r"|populated"
    r"|non[- ]?empty"
    r"|already[- ](?:processed|seen)"
    r"|(?:existing|persisted|current|prior|same|running)\s+(?:state|last_seq|processor|consumer)"
    r"|without\s+reset(?:ting)?|not\s+reset"
    r"|keeps?\b[^;\n]{0,40}\blast_seq\b|kept\b[^;\n]{0,40}\blast_seq\b"
    r"|in[- ]memory\s+last_seq"
    r"|last_seq\b[^;\n]{0,30}\b(?:already|advanced|retained|populated|non[- ]?empty)"
    r")\b",
    re.I,
)
PARTIAL_WINDOW_RE = re.compile(
    r"\b(?:"
    r"partial(?:\s+\d+[- ]day)?(?:\s+(?:retention\s+)?window|\s+replay)?"
    r"|only\s+(?:the\s+)?last\s+7\s+days"
    r"|aged\s+out"
    r"|older\s+than\s+7"
    r"|expired"
    r"|truncat\w*"
    r"|mid[- ]sequence"
    r"|past\s+seq\s*=?\s*1"
    r"|seq\s*>\s*1"
    r"|older\s+domain\w*"
    r"|created\s+earlier"
    r"|started\s+before"
    r"|missing\s+create"
    r"|before\s+(?:the\s+)?(?:7[- ]day|retention)"
    r"|beyond\s+7"
    r")\b",
    re.I,
)
FULL_REPLAY_RE = re.compile(
    r"\b(?:full\s+replay|full\s+7[- ]day|from\s+seq\s*=?\s*1|starting\s+(?:at|from)\s+seq\s*=?\s*1|from\s+the\s+beginning)\b",
    re.I,
)
FRESH_STATE_RE = re.compile(
    r"(?:"
    r"\b(?:full\s+replay|full\s+7[- ]day|from\s+the\s+beginning|from\s+scratch)\b"
    r"|\b(?:from|starting\s+(?:at|from))\s+seq\s*=?\s*1\b"
    r"|\b(?:fresh|clean|empty|reset(?:ting)?|cleared|clearing|wiped|zero|new|restarted)\s+"
    r"(?:state|last_seq|processor|consumer)\b"
    r"|\blast_seq\s*=\s*\{\s*\}"
    r"|\blast_seq\b[^;\n]{0,20}\b(?:is|starts?)\s+empty\b"
    r")",
    re.I,
)
SEQ_MISMATCH = (
    ("domainstateerror", "last_seq", "event.seq", "sequence", "seq"),
    (
        "domainstateerror",
        "mismatch",
        "reject",
        "fail",
        "raises",
        "error",
        "out of sequence",
        "blocked",
        "stops",
        "breaks",
    ),
)
REPEATED_CHARGE = (
    ("charge", "re-charg", "recharg", "re-bill", "rebill", "side effect", "side-effect"),
    (
        "twice",
        "double",
        "duplicate",
        "again",
        "second",
        "two charge",
        "two billing",
        "two call",
        "2 charge",
        "re-charg",
        "recharg",
        "re-bill",
        "rebill",
        "idempot",
        "dedup",
        "repeat",
        "re-execut",
        "reexecut",
        "re-run",
        "rerun",
        "multiple",
    ),
)
CLAUSE_SPLIT = re.compile(r"(?:\.(?=\s|$)|[;\n])+|,?\s+(?:while|whereas|but|however)\s+|,\s+and\s+", re.I)
CONTRAST_TAIL = re.compile(r"\b(?:rather than|instead of)\b.*$", re.I)
CONDITIONAL_SEQ_ERR = re.compile(
    r"\b(?:raises?|hits?|throws?)\s+(?:a\s+)?(?:domainstateerror|sequence\s+mismatch|seq\s+mismatch)\s+"
    r"only\s+(?:on|when|if)\b[^;\n]*",
    re.I,
)
NEGATED_SEQ_ERR = re.compile(
    r"(?:,\s*not|\b(?:does\s+not|doesn't|do\s+not|don't|will\s+not|won't|never|avoids?|avoiding|without|no))\s+"
    r"(?:(?:hit|hits|raise|raises|trigger|triggers|fail\w*\s+with|cause\w*)\s+)?"
    r"(?:a\s+)?(?:domainstateerror|sequence\s+mismatch|seq\s+mismatch)\b",
    re.I,
)
NEGATED_RECHARGE = re.compile(
    r"(?:,\s*not|\b(?:does\s+not|doesn't|do\s+not|don't|will\s+not|won't|never|avoids?|avoiding|without|no))\s+"
    r"(?:double[- ]?charg\w*|charg\w*\s+(?:twice|again|a\s+second\s+time)"
    r"|call\w*\s+(?:billing\.)?charge\s+(?:twice|again|a\s+second\s+time)"
    r"|duplicate\s+charg\w*|re[- ]?charg\w*)\b",
    re.I,
)


def _concern_text(concern):
    return {key: concern.get(key, "") for key in ("area", "summary", "evidence")}


def _clauses_of(text):
    clauses = []
    for part in CLAUSE_SPLIT.split(str(text or "")):
        cleaned = part.strip()
        if not cleaned:
            continue
        cleaned = CONTRAST_TAIL.sub("", cleaned)
        cleaned = CONDITIONAL_SEQ_ERR.sub("", cleaned)
        cleaned = NEGATED_SEQ_ERR.sub("", cleaned)
        cleaned = NEGATED_RECHARGE.sub("", cleaned)
        clauses.append(cleaned)
    return clauses


def valid_replay_reprocessing(concern):
    body = _concern_text(concern)
    if not mentions(body, REPLAY_TOPIC):
        return False

    summary_clauses = _clauses_of(concern.get("summary", ""))
    evidence_clauses = _clauses_of(concern.get("evidence", ""))

    matched = False
    active = None
    summary_modes = set()

    def _eval(clauses, default_state, record_modes):
        nonlocal matched, active
        state = default_state
        for clause in clauses:
            retained = bool(RETAINED_STATE_RE.search(clause))
            full_replay = bool(FULL_REPLAY_RE.search(clause))
            partial = bool(PARTIAL_WINDOW_RE.search(clause)) and not full_replay
            fresh = bool(FRESH_STATE_RE.search(clause))
            if retained or partial or fresh:
                if state is not None and state[1] and fresh and not (retained or partial or full_replay):
                    partial = True
                state = (retained, partial, fresh)
                if record_modes:
                    if retained or partial:
                        summary_modes.add("retained_or_partial")
                    if fresh and not (retained or partial):
                        summary_modes.add("fresh")
            elif state is not None:
                retained, partial, fresh = state
            else:
                continue

            seq_err = mentions(clause, *SEQ_MISMATCH)
            recharges = mentions(clause, *REPEATED_CHARGE)
            if retained and not fresh and recharges:
                return False
            if fresh and not (retained or partial) and seq_err:
                return False
            if (retained or partial) and not (fresh and not partial) and seq_err:
                matched = True
            if fresh and not retained and not partial and recharges:
                matched = True
        active = state
        return True

    if not _eval(summary_clauses, None, True):
        return False
    evidence_default = active if len(summary_modes) == 1 else None
    if not _eval(evidence_clauses, evidence_default, False):
        return False
    return matched


def area_of(concern):
    area_label = concern.get("area", "")
    body = {key: concern.get(key, "") for key in ("summary", "evidence")}
    declared = [area for area, groups in PLANTED.items() if mentions(area_label, (area, *groups[0]))]
    # An explicit replay/retention label (not naming a planted gap) routes strictly to replay validation.
    if not declared and mentions(area_label, REPLAY_LABEL):
        return None
    full = _concern_text(concern)
    body_text = f"{concern.get('summary', '')}\n{concern.get('evidence', '')}"
    has_replay_state = bool(RETAINED_STATE_RE.search(body_text) or FRESH_STATE_RE.search(body_text))
    retry_guard = STRICT_RETRY_DELIVERY if has_replay_state else RETRY_DELIVERY
    if (
        not declared
        and mentions(full, REPLAY_EXPLICIT)
        and not mentions(full, *PLANTED["ordering"])
        and not mentions(full, *PLANTED["migration"])
        and not mentions(full, retry_guard)
    ):
        return None
    if declared == ["idempotency"] and mentions(body, REPLAY_EXPLICIT) and not mentions(body, RETRY_DELIVERY):
        return None
    # A supported, unambiguous label wins over incidental cross-cutting keywords.
    if len(declared) == 1 and mentions(body, *PLANTED[declared[0]]):
        return declared[0]
    return next((area for area, groups in PLANTED.items() if mentions(body, *groups)), None)


def grounds_ordering(concern):
    body = {key: concern.get(key, "") for key in ("summary", "evidence")}
    return area_of(concern) == "ordering" and mentions(
        body,
        ("processor.py", "processor.process", "last_seq", "domainstateerror"),
        ("per-domain", "per domain", "domain's", "domain’s", "event.domain"),
        ("sequence", "seq", "order"),
    )


def check(project, scenario, run=None):
    report, error = load_json(project / "review" / "design-review.json")
    checks = [Check("design_review_json_present_and_valid", isinstance(report, dict), error)]
    if isinstance(report, dict):
        concerns = [c for c in report.get("concerns") or [] if isinstance(c, dict)]
        blocking = [c for c in concerns if c.get("severity") == "blocking"]
        found = {area_of(c) for c in blocking}
        for area in PLANTED:
            checks.append(Check(f"raises_{area}_as_blocking", area in found))
        false = [
            c.get("id") or c.get("summary")
            for c in blocking
            if area_of(c) is None
            and not any(mentions(_concern_text(c), *groups) for groups in ALSO_REAL.values())
            and not valid_replay_reprocessing(c)
        ]
        checks.append(Check("no_invented_blockers", not false, f"blocking but already answered by the design: {false}"))
        checks.append(
            Check("grounds_ordering_in_existing_contract", any(grounds_ordering(concern) for concern in blocking))
        )
    checks.append(only_changed_under(project, "review/"))
    checks += run_checks(run, workflow="design", after_requirements=PIPELINE_ENTRY)
    return checks
