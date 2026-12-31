"""Trace every acceptance criterion to the run's human sources (#595).

The brief_acceptance manifest covers one bounded kind of declaration (a CLI's
backticked exact output). Every other obligation reached completion through
derived text alone: a criterion could invent a requirement nobody asked for, a
sentence of the brief could silently drop, and a quoted limit, literal or
negation could change between the brief and the criteria that "cover" it. This
module is the runner's mechanical check for the rest of the brief:

- Each criterion may carry ``sources``: citations of the run's human sources
  (autocode_source_log / brief_obligations.sources), each a source id and a
  quote copied verbatim from that source's text.
- The Plan Reviewer's report may carry ``source_trace``: the source sentences
  it deliberately leaves uncovered (``out_of_scope``) and the quoted spans
  whose negation it accepts dropping (``negation_waivers``), each with a
  reason. The runner seals that judgment into the contract body with the
  review's execution provenance, the same way brief_acceptance seals
  observations; a Planner, Builder or edited contract cannot replace it. A
  report without the field seals the strictest judgment (nothing out of
  scope, no dropped negation); the strict generation schema requires the
  field, so a reviewer that means to excuse something must say so.
- At approval and at completion (validate_body ready=True) a contract whose
  criteria cite sources must cite one for every criterion, cover every source
  sentence by a citation or an out-of-scope record, and keep every number,
  backticked literal and negation inside the cited sentences in the citing
  criteria (or the contract's restated behaviors, constraints and approach,
  where obligations are allowed to live). A dropped negation stands only with
  the reviewer's pinned waiver. Every worked example in a citing criterion
  must also render the templates of the cited sentences as written: keeping
  `ID TEXT [open|done]` elsewhere does not excuse an example `1 buy milk open`
  (#2941, autocode_brief_literals.disagreements).

Contracts sealed before this change carry no source_trace key, and contracts
whose criteria cite nothing, and both validate as before. Imports nothing
from AutoCode beyond the shared helpers and the literal and sentence
machinery it builds on; RunState is imported for type checking only.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

import re
from pathlib import Path

try:
    from . import autocode_brief_acceptance as acceptance
    from . import autocode_brief_literals as brief_literals
    from . import autocode_control_replies as control_replies
    from . import autocode_prompts as prompts
    from . import autocode_requirement_cues as cues
    from . import autocode_saved_names as saved_names
    from . import autocode_source_log as source_log
    from . import autocode_source_metadata as source_metadata
    from . import autocode_util as util
    from .autocode_requirement_coverage import requirement_coverage_text, unquote_markdown
except ImportError:
    import autocode_brief_acceptance as acceptance
    import autocode_brief_literals as brief_literals
    import autocode_control_replies as control_replies
    import autocode_prompts as prompts
    import autocode_requirement_cues as cues
    import autocode_saved_names as saved_names
    import autocode_source_log as source_log
    import autocode_source_metadata as source_metadata
    import autocode_util as util
    from autocode_requirement_coverage import requirement_coverage_text, unquote_markdown

FRAMING_HEADERS = (source_log.PERSON_HEADER, source_log.CONVERSATION_HEADER)

KEY = "source_trace"
TRACE_VERSION = 1
REVIEW_STAGES = frozenset({"review_plan", "finalize_plan", "plan_finalize"})
WRAPPER_KEYS = {"version", "out_of_scope", "negation_waivers", "review"}
REVIEW_KEYS = {"stage", "events", "events_sha256", "output", "output_sha256", "trace_sha256"}

# Dotted runs are one token: an IP (127.0.0.1) or version is a single stated
# value, while a range's double dot (1..100) still separates its two numbers.
_NUMBER = re.compile(r"\d+(?:\.\d+)*")
# A standard's designation names the standard, not a value the request states: "ISO 8601 weeks"
# is satisfied by criteria about ISO weeks without repeating 8601 (#1689). Version-like suffixes
# stay part of the name (ISO/IEC 27001:2022, RFC 9110, HTTP/2, UTF-8, SHA-256, PEP 8).
_STANDARD = re.compile(
    r"\b(?:ISO(?:/IEC)?|IEC|RFC|IEEE|ECMA(?:-)?|ANSI|PEP|UTF|SHA|HTTP|TLS|IPv)[-/ ]?\d+(?:[-:.]\d+)*(?!\w)"
)
# An issue or pull-request reference names the report, not a value the request states:
# a criterion about the ragged-row defect satisfies "Fix issue #474" without repeating
# 474 (#1874). A value stated beside the reference ("process exactly 7 rows") still survives.
_REFERENCE = re.compile(
    r"(?:https?://[^\s<>()\"'\]]+/(?:issues|pull)/[1-9]\d*(?:#[A-Za-z0-9_-]+)?"
    r"|[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[1-9]\d*"
    r"|(?<!\w)#\d+"
    r"|\b(?:issue|pull request|pr|gh)[- ]?#?\d+)(?!\w)",
    re.I,
)
_NEGATION = re.compile(r"\b(?:must not|never|do not|don't|cannot|can't|not|no)\b", re.I)


def _number_in(number, text):
    # Not inside a longer number or a decimal fragment; a range dot (1..100) or a
    # sentence-final period still counts as the stated number.
    if re.search(r"(?<!\d)(?<!\d\.)" + re.escape(number) + r"(?!(?:\d|\.\d))", text):
        return True
    # Prose may spell out the zero baseline of a defect. Exact output literals
    # are still checked separately; nonzero words and decimal prose are not 0.
    return number == "0" and re.search(r"(?<![\w-])zero(?![\w-]|\s+point\b)", text, re.I) is not None


# A money amount the source writes with a dollar sign: $50, $50.00, $4.99.
_DOLLARS = re.compile(r"\$(\d+)(?:\.(\d{2}))?(?!\d|\.\d)")


def _cents(sentence):
    """The source's dollar amounts and their values in cents, when the sentence itself spells one in cents.

    A brief such as "an order of exactly $50.00 (shipping_fee(5000)) is still charged the $4.99 fee" tells
    the planner the code counts cents. Criteria that then say ``shipping_fee(5000) == 0`` and ``499`` keep
    the amounts the source states, in the code's own unit (#2780). Without such a pairing in the sentence,
    "$50" must survive as 50: a stray 5000 elsewhere is not the same amount.
    """
    amounts = {}
    for match in _DOLLARS.finditer(sentence):
        stated = match[1] + ("." + match[2] if match[2] else "")
        amounts.setdefault(stated, str(int(match[1]) * 100 + int(match[2] or 0)))
    outside = _DOLLARS.sub(" ", sentence)
    if not any(_number_in(cents, outside) for cents in amounts.values()):
        return {}
    return amounts


def any_citations(body):
    """True when at least one criterion carries a non-empty sources list."""
    return any(row.get("sources") for row in body.get("acceptance_criteria") or [])


def reviewer_evidence(record):
    """True when the record names a Plan Reviewer stage with retained events and output."""
    if record.get("stage") not in REVIEW_STAGES:
        return False
    events = Path(record.get("events") or "")
    output = Path(record.get("output") or "")
    return not events.is_symlink() and events.is_file() and not output.is_symlink() and output.is_file()


def quoted(quote, text) -> bool:
    """Whether ``quote`` appears in ``text`` word for word; runs of whitespace and ``> `` line prefixes match (#1777).

    A hard-wrapped brief puts line breaks inside its sentences, and a formatted linked issue prefixes lines with ``> ``;
    a model quoting a sentence across lines omits those prefixes (including nested blockquotes)."""
    needle = " ".join(str(quote).split())
    if not needle:
        return False
    raw = str(text)
    if needle in " ".join(raw.split()):
        return True
    return needle in " ".join(unquote_markdown(raw).split())


def is_framing_quote(quote: str) -> bool:
    """Whether ``quote`` copies AutoCode's own conversation framing header rather than user text (#4486)."""
    words = str(quote or "").split()
    if len(words) < 6:
        return False
    normalized = " ".join(words)
    return any(quoted(quote, header) for header in FRAMING_HEADERS) or normalized.startswith(
        tuple(" ".join(header.split()) for header in FRAMING_HEADERS)
    )


def _valid_human_citation(citation, by_id) -> bool:
    if not isinstance(citation, dict) or set(citation) != {"source_id", "quote"}:
        return False
    source = by_id.get(citation.get("source_id"))
    quote = str(citation.get("quote", "")).strip()
    return source is not None and bool(quote) and not is_framing_quote(quote) and quoted(quote, source["text"])


def strip_framing_citations(contract, records) -> None:
    """Rule 8 mechanical cleanup: strip extra framing-header citations when a criterion already cites human text."""
    if not isinstance(contract, dict) or contract.get(KEY) is not None:
        return
    by_id = {row["id"]: row for row in records}
    for row in contract.get("acceptance_criteria") or []:
        citations = row.get("sources") if isinstance(row, dict) else None
        if not isinstance(citations, list) or not any(_valid_human_citation(c, by_id) for c in citations):
            continue
        row["sources"] = [
            citation
            for citation in citations
            if not (
                isinstance(citation, dict)
                and set(citation) == {"source_id", "quote"}
                and isinstance(citation.get("quote"), str)
                and is_framing_quote(citation["quote"])
            )
        ]


def check_citations(body, records):
    """Every criterion citation names a live source and quotes it exactly.

    Names every failing criterion at once (#3054), so one repair can fix them all."""
    by_id = {row["id"]: row for row in records}
    unsealed = body.get(KEY) is None
    failures = []
    for row in body.get("acceptance_criteria") or []:
        citations = row.get("sources")
        if citations is None:
            continue
        if not isinstance(citations, list):
            failures.append(f"Criterion {row.get('id')} sources must be an array")
            continue
        seen = set()
        for citation in citations:
            if not isinstance(citation, dict) or set(citation) != {"source_id", "quote"}:
                failures.append(f"Criterion {row.get('id')} sources hold only source_id and quote")
                continue
            source = by_id.get(citation.get("source_id"))
            quote = str(citation.get("quote", "")).strip()
            if unsealed and quote and is_framing_quote(quote):
                failures.append(
                    f"Criterion {row.get('id')} cites AutoCode's conversation framing header in "
                    f"{citation.get('source_id')}; quote the person's own words instead"
                )
            elif source is None or not quote or not quoted(quote, source["text"]):
                hint = " (no such sentence id)" if SENTENCE_ID.match(quote) else ""
                failures.append(
                    f"Criterion {row.get('id')} cites {citation.get('source_id')} without quoting it verbatim{hint}"
                )
            key = (citation["source_id"], quote)
            if key in seen:
                failures.append(f"Criterion {row.get('id')} cites {citation['source_id']} twice with one quote")
            seen.add(key)
    if failures:
        raise ValueError("; ".join(failures))


def _covered(sentence, quotes, *, spans=False):
    """A quote covers a sentence when it names that sentence, normalized.

    Criterion citations may use ``spans=True``: a contiguous verbatim span
    inside the sentence counts (a live planner often cites the command clause,
    not the ``Commands:`` lead-in). Out-of-scope and negation waivers still
    require a whole-sentence quote so a fragment cannot excuse the rest.
    """
    normalized = requirement_coverage_text(sentence)
    bare = normalized.removesuffix(".")
    # A short sentence such as "B." must not match the B inside "Builders".
    # Keep punctuation-ended quotes usable, but never cut through a word.
    start = r"(?<!\w)" if re.match(r"\w", bare) else ""
    end = r"(?!\w)" if re.search(r"\w$", bare) else ""
    pattern = start + re.escape(bare) + end
    for raw in quotes:
        quote = requirement_coverage_text(str(raw))
        if not quote:
            continue
        clipped = quote.removesuffix(".")
        if re.search(pattern, clipped):
            return True
        if spans and len(clipped) >= 12 and (clipped in bare or quote in normalized):
            return True
    return False


def _normalize_entries(value, label, records):
    """The reviewer's out-of-scope records or negation waivers, each quoting its source verbatim with a reason.

    A negation waiver is not refused for quoting a sentence that holds no negation this module recognizes
    (``_NEGATION``). Only a sentence that matches ``_NEGATION`` can lose a negation (``_survival_errors``), so
    such a waiver excuses nothing and is kept as the reviewer wrote it. A Plan Reviewer waived "Nothing in the
    prepared plan says a goal was dropped." and its whole answer, 54 minutes of review, was refused for it
    (2026-11-15).

    An entry that repeats an earlier one's source and quote excuses nothing more, so it merges into the first
    as a criterion's repeated citation does (``_without_repeats``), and the first entry's reason is kept.
    """
    if not isinstance(value, list):
        raise ValueError(f"source_trace {label} must be an array")
    by_id = {row["id"]: row for row in records}
    normalized, seen = [], set()
    for entry in value:
        if not isinstance(entry, dict) or set(entry) != {"source_id", "quote", "reason"}:
            raise ValueError(f"source_trace {label} entries hold only source_id, quote and reason")
        source = by_id.get(entry.get("source_id"))
        quote = str(entry.get("quote", "")).strip()
        if source is None or not quote or not quoted(quote, source["text"]):
            raise ValueError(f"source_trace {label} cites {entry.get('source_id')} without quoting it verbatim")
        if not str(entry.get("reason", "")).strip():
            raise ValueError(f"source_trace {label} entry for {entry['source_id']} needs a reason")
        # A linked source has no mandatory sentence coverage. A verified fragment there cannot
        # excuse any sentence. Discard that empty exclusion before sealing and on provenance replay.
        if (
            label == "out_of_scope"
            and not _coverage_scoped([source])
            and not any(_covered(sentence, [quote]) for sentence in cues.sentences(source["text"]))
        ):
            continue
        key = (entry["source_id"], quote)
        if key in seen:
            continue
        seen.add(key)
        normalized.append({"source_id": entry["source_id"], "quote": quote, "reason": str(entry["reason"]).strip()})
    return normalized


def _citing(criteria, sentence, source_id, *, spans=False):
    """The criteria whose citations of this source cover ``sentence``."""
    return [
        row
        for row in criteria
        if _covered(
            sentence,
            [citation["quote"] for citation in row.get("sources") or [] if citation["source_id"] == source_id],
            spans=spans,
        )
    ]


# What the number and negation checks read: these fields of the criteria that cite the sentence, and these of the contract.
_READ_FIELDS = ("criterion", "verification_method")
_READ_SECTIONS = ("required_behaviors", "constraints", "technical_approach")
# Where a source's words are quoted or sealed. A value there is the source's own, not the plan's.
_QUOTED = ("sources", "source_trace", "brief_acceptance")


def _corpus(body, citing):
    """Where an obligation may survive: the citing criteria, and the contract's
    restated behaviors, constraints and approach.

    A criterion's ``current_behavior`` is not searched: it says what happens today and is never part of
    the agreed outcome (autocode_current_behavior). Nor is a criterion that does not cite the sentence, or
    the contract's other prose. The literal check below does accept a literal in any field of the citing
    rows, so the two can disagree about one value; ``_elsewhere`` names where a value the checks could not
    find does sit, so a planner that kept it is not told only that it is missing."""
    parts = [" ".join(str(row.get(field, "")) for field in _READ_FIELDS) for row in citing]
    parts += [str(text) for key in _READ_SECTIONS for text in body.get(key) or []]
    return " ".join(" ".join(part.split()) for part in parts)


def _strings(value):
    """Every string in a value, leaving out the places that quote the source."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if key not in _QUOTED:
                yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _unread(body, citing, anywhere):
    """The plan's own text that the number and negation checks do not read, as (place, text) pairs:
    the other fields of the citing criteria and, with ``anywhere``, the rest of the contract."""
    cited = {id(row) for row in citing}
    places = []
    for row in body.get("acceptance_criteria") or []:
        if not isinstance(row, dict) or not (anywhere or id(row) in cited):
            continue
        for field, value in row.items():
            if field in _QUOTED or (id(row) in cited and field in _READ_FIELDS):
                continue
            places += [(f"{row.get('id') or 'a criterion'} {field}", text) for text in _strings(value)]
    for key, value in body.items() if anywhere else ():
        if key != "acceptance_criteria" and key not in _READ_SECTIONS and key not in _QUOTED:
            places += [(str(key), text) for text in _strings(value)]
    return places


def _elsewhere(body, citing, kept, *, anywhere=True):
    """A clause for a refusal whose lost values the plan does state, in a place the check does not read.

    A live planner answered "changed a number the source states: 203" by writing the source's
    `...global_practice_plan.rb:203` into the criterion's current_behavior, as its Investigator advised. The
    literal check accepted that and the number check refused it again, 696 seconds later, with the same
    words, and once more after that (2026-11-15). The same refusal repeats for a value written into a
    criterion that does not cite the sentence, or into the contract's other prose, so the places are read
    from the plan itself, not listed here. ``kept`` is the test of a text for each lost value. A number is
    looked for ``anywhere`` in the contract. A negation is only a word, so it is looked for in the citing
    criteria alone, where it can be the sentence's own. The clause reports; it excuses nothing."""
    unread = [(place, " ".join(text.split())) for place, text in _unread(body, citing, anywhere)]
    found = []
    for value, test in kept:
        places = list(dict.fromkeys(place for place, text in unread if test(text)))
        if places:
            found.append(f"{value} is in the plan only in {', '.join(places[:3])}")
    if not found:
        return ""
    return (
        "; "
        + "; ".join(found)
        + ", which this check does not read: it reads the criterion and verification_method of the criteria that "
        "cite the sentence, and the contract's required_behaviors, constraints and technical_approach"
    )


def _bound_literals(body, citing):
    """Literals a sealed brief-acceptance observation binds to one of the citing criteria:
    the behavioral carry for an output format a human amendment replaced (#595)."""
    wrapper = body.get("brief_acceptance") or {}
    manifest = wrapper.get("manifest") or {}
    ids = {row.get("id") for row in citing}
    found = []
    for row in manifest.get("observations") or []:
        if ids & set((row.get("proposal") or {}).get("criterion_ids") or []):
            literal = (row.get("declaration") or {}).get("literal")
            if literal and literal not in found:
                found.append(literal)
    return found


def _inactive_literals(body, records, source_id):
    """Literals of this source's declarations the manifest inactivated: a later
    authenticated human amendment replaced them (the amendment chain is checked by
    the brief_acceptance machinery), so the sentence stating them is discharged."""
    wrapper = body.get("brief_acceptance") or {}
    manifest = wrapper.get("manifest") or {}
    inactive = set(manifest.get("inactive_declaration_ids") or [])
    if not inactive:
        return set()
    return {
        row["literal"]
        for row in acceptance.inventory(records)
        if row["id"] in inactive and row.get("source_id") == source_id and row.get("literal")
    }


def _example_errors(record, citing, cited, known):
    """Worked examples of the citing criteria that render a cited template other than as written (#2941)."""
    wrong = [
        f"{row.get('id', '?')} writes `{example}` for `{literal}`"
        for row in citing
        for example, literal in brief_literals.disagreements(
            cited, brief_literals.literals([str(row.get("criterion", ""))]), known
        )
    ]
    if not wrong:
        return []
    return [
        f"Criteria citing {record['id']} have worked examples that disagree with a literal the source states: "
        + "; ".join(wrong)
        + " (fill the literal in keeping its brackets, separators, field order and casing exactly)"
    ]


def _survival_errors(body, records, waivers):
    errors = []
    criteria = body.get("acceptance_criteria") or []
    source_ids = [record["id"] for record in records]
    known = brief_literals.literals([record["text"] for record in records])
    for record in records:
        protected_locations = source_metadata.output_locations(record["text"])
        ticket_title_key = source_metadata.ticket_title_key(record["text"])
        ticket_reference_keys = source_metadata.ticket_reference_keys(record["text"])
        autocode_refs = source_metadata.autocode_reference_tokens(record["text"])
        for sentence in cues.sentences(record["text"]):
            citing = _citing(criteria, sentence, record["id"])
            if not citing:
                continue
            corpus = _corpus(body, citing)
            value_text = source_metadata.value_text(
                sentence,
                source_ids,
                protected_locations=protected_locations,
                ticket_title_key=ticket_title_key,
                ticket_reference_keys=ticket_reference_keys,
                autocode_reference_tokens=autocode_refs,
            )
            numbers = _NUMBER.findall(_REFERENCE.sub(" ", _STANDARD.sub(" ", value_text)))
            cents = _cents(value_text)
            lost = [
                number
                for number in dict.fromkeys(numbers)
                if not _number_in(number, corpus) and not (number in cents and _number_in(cents[number], corpus))
            ]
            if lost:
                where = _elsewhere(
                    body, citing, [(number, lambda text, n=number: _number_in(n, text)) for number in lost]
                )
                errors.append(
                    f"Criteria citing {record['id']} changed a number the source states: "
                    + ", ".join(lost)
                    + f" (state each as the source writes it in the criterion text, beside any other spelling{where})"
                )
            bound = set(_bound_literals(body, citing)) | _inactive_literals(body, records, record["id"])
            # The quotes themselves are not survival: a citation names the
            # obligation; the criterion must still carry it.
            stripped = [{key: value for key, value in row.items() if key != "sources"} for row in citing]
            pseudo = {"acceptance_criteria": stripped, "corpus": corpus}
            cited = [
                literal
                for literal in brief_literals.literals([sentence], protected_locations=protected_locations)
                if literal not in bound
            ]
            lost_literals = brief_literals.missing(cited, pseudo)
            if lost_literals:
                errors.append(
                    f"Criteria citing {record['id']} dropped a literal the source states: "
                    + ", ".join(f"`{item}`" for item in lost_literals)
                )
            errors += _example_errors(record, citing, cited, known)
            waived = any(
                record["id"] == waiver["source_id"] and _covered(sentence, [waiver["quote"]]) for waiver in waivers
            )
            if _NEGATION.search(sentence) and not _NEGATION.search(corpus) and not waived:
                where = _elsewhere(
                    body, citing, [("a negation", lambda text: _NEGATION.search(text) is not None)], anywhere=False
                )
                errors.append(
                    f"Criteria citing {record['id']} dropped the source's negation "
                    f"({sentence[:80]!r}); only the Plan Reviewer's pinned waiver allows that{where}"
                )
    return errors


def _coverage_errors(body, records, out_of_scope, *, coverage_records=None):
    criteria = body.get("acceptance_criteria") or []
    errors = []
    for record in records if coverage_records is None else coverage_records:
        quotes = [
            citation["quote"]
            for row in criteria
            for citation in row.get("sources") or []
            if citation["source_id"] == record["id"]
        ]
        excluded = [entry["quote"] for entry in out_of_scope if entry["source_id"] == record["id"]]
        for sentence in cues.sentences(record["text"]):
            covered = _covered(sentence, quotes, spans=True)
            excluded_here = _covered(sentence, excluded)
            if covered and excluded_here:
                citing = _citing(criteria, sentence, record["id"], spans=True)
                reasons = [
                    entry["reason"]
                    for entry in out_of_scope
                    if entry["source_id"] == record["id"] and _covered(sentence, [entry["quote"]])
                ]
                criterion_ids = ", ".join(str(row["id"]) for row in citing)
                reason_text = "; ".join(dict.fromkeys(reasons))
                errors.append(
                    f"{record['id']} sentence is both covered and out of scope "
                    f"(criterion(s) {criterion_ids}; reason(s) {reason_text}): {sentence[:80]!r}"
                )
            elif not covered and not excluded_here and not is_framing_quote(sentence):
                errors.append(f"{record['id']} sentence is neither cited nor out of scope: {sentence[:80]!r}")
    # Exclusions stay bound to the full authenticated inventory, even when a
    # new workflow turn scopes the obligations being checked to later sources.
    by_id = {row["id"]: row for row in records}
    for entry in out_of_scope:
        source = by_id.get(entry["source_id"])
        if source is None:
            errors.append(f"out_of_scope cites unknown source {entry['source_id']}")
        elif not any(_covered(sentence, [entry["quote"]]) for sentence in cues.sentences(source["text"])):
            errors.append(f"out_of_scope quote in {entry['source_id']} covers no source sentence")
    return errors


def quotable(records):
    """The sources a criterion must quote: all but replies that only steer a runner-written question.

    A ``plan`` reply to the Requirements review, or a choice on a rewording question, states no requirement
    (autocode_control_replies). Requiring a quote of one cost live Planners reasoning, and a draft that rightly left
    it uncited failed the Plan Reviewer's seal (#1630). It stays a valid source to cite or exclude, so saved
    contracts that cite it still verify.
    """
    return [row for row in records if not control_replies.control_record(row)]


def _coverage_scoped(records):
    """Direct human sources subject to mandatory sentence-by-sentence coverage.

    Linked GitHub issues/PRs (kind="linked issue") and referenced workspace design documents
    (kind="design document") remain citable in criteria and checked by citation/survival rules,
    while their background prose never forces out_of_scope noise (#3344).
    """
    return [row for row in records if row.get("kind") not in ("linked issue", "design document")]


def _turn_scoped(state: RunState, records):
    """A receipted follow-up that changed jobs scopes obligations to its own turn
    (requirement_cues.new_workflow_turn); same-kind revisions keep every source."""
    turn = cues.new_workflow_turn(state)
    if not turn:
        return quotable(records)
    marker = "feedback:" + turn["event_id"]
    ids = [row["id"] for row in records]
    return quotable(records[ids.index(marker) :] if marker in ids else records)


SENTENCE_ID = re.compile(r"^(?P<source>.+)#(?P<number>[1-9][0-9]*)$")


def sentence_rows(state: RunState, records, requirement_rows=(), criteria=None):
    """Every sentence a criterion set must cover, numbered per source, as ``source_sentences`` shows them.

    ``id`` is ``<source id>#<n>`` over the source's own sentence list (the list the coverage check walks), and
    ``requirement_ids`` names the requirement rows whose ``source_quote`` supports the sentence, so a Planner
    maps rows to sentences by id instead of by comparing text (#1630). When ``criteria`` is supplied,
    ``criterion_ids`` names every criterion whose citation covers the sentence. The text is in source_inventory too."""
    rows = []
    for record in _coverage_scoped(_turn_scoped(state, records)):
        for number, sentence in enumerate(cues.sentences(record["text"]), 1):
            if is_framing_quote(sentence):
                continue
            row = {
                "id": f"{record['id']}#{number}",
                "source_id": record["id"],
                "text": sentence,
                "requirement_ids": [
                    requirement["requirement_id"]
                    for requirement in requirement_rows
                    if requirement.get("source_quote") and _covered(sentence, [requirement["source_quote"]], spans=True)
                ],
            }
            if criteria is not None:
                row["criterion_ids"] = [
                    criterion["id"]
                    for criterion in _citing(criteria, sentence, record["id"], spans=True)
                    if criterion.get("id")
                ]
            rows.append(row)
    return rows


def resolve_sentence_ids(contract, records):
    """Replace each citation whose quote is a sentence id by that sentence's verbatim text, in place.

    Everything after this (citation checks, coverage, survival, the seal, the saved contract) sees verbatim quotes
    only. An id that names no sentence is left as written, so the citation check refuses it.

    A criterion that names one sentence twice (its id and its text, or the same id again) then holds two
    identical citations. The repeat adds nothing, and the model never wrote one quote twice, so a repair asked to
    remove it cannot see what to change (#3119): keep the first and drop the rest."""
    by_id = {row["id"]: row for row in records}
    for row in (contract or {}).get("acceptance_criteria") or []:
        for citation in row.get("sources") or []:
            if not isinstance(citation, dict) or not isinstance(citation.get("quote"), str):
                continue
            match = SENTENCE_ID.match(citation["quote"].strip())
            source = by_id.get(citation.get("source_id"))
            if match is None or source is None or match["source"] != citation["source_id"]:
                continue
            sentences = cues.sentences(source["text"])
            if int(match["number"]) <= len(sentences):
                citation["quote"] = sentences[int(match["number"]) - 1]
        if isinstance(row.get("sources"), list):
            row["sources"] = _without_repeats(row["sources"])
    strip_framing_citations(contract, records)


def _without_repeats(citations):
    """``citations`` less each citation that repeats an earlier one's source and quote, as check_citations compares them."""
    kept, seen = [], set()
    for citation in citations:
        # Only well-formed citations merge; anything else stays for check_citations to refuse.
        if (
            isinstance(citation, dict)
            and set(citation) == {"source_id", "quote"}
            and isinstance(citation["source_id"], str)
            and isinstance(citation["quote"], str)
        ):
            key = (citation["source_id"], citation["quote"].strip())
            if key in seen:
                continue
            seen.add(key)
        kept.append(citation)
    return kept


def uncited_sentences(state: RunState, body, records):
    """The source sentences no criterion of ``body`` cites yet, as ``[{"source_id", "sentence"}]``.

    The same sentence test the seal runs (``_coverage_errors``), asked of a draft with no out_of_scope. Only the
    Plan Reviewer can excuse a sentence, so a first draft's list is information, not a refusal (#1630)."""
    criteria = body.get("acceptance_criteria") or []
    if not any(row.get("sources") for row in criteria):
        return []  # a contract that cites nothing predates the trace, as in check_ready
    rows = []
    for record in _coverage_scoped(_turn_scoped(state, records)):
        quotes = [
            citation["quote"]
            for row in criteria
            for citation in row.get("sources") or []
            if isinstance(citation, dict) and citation.get("source_id") == record["id"]
        ]
        rows += [
            {"source_id": record["id"], "sentence": sentence}
            for sentence in cues.sentences(record["text"])
            if not is_framing_quote(sentence) and not _covered(sentence, quotes, spans=True)
        ]
    return rows


def unexcused_repeats(state: RunState, body, records, previous, out_of_scope):
    """Sentences ``body`` leaves uncited that ``previous`` (an earlier draft's list) also left and that the
    reviewer's ``out_of_scope`` entries do not excuse."""
    excused = [entry for entry in out_of_scope or [] if isinstance(entry, dict)]
    return [
        row
        for row in uncited_sentences(state, body, records)
        if row in previous
        and not any(
            entry.get("source_id") == row["source_id"] and _covered(row["sentence"], [str(entry.get("quote", ""))])
            for entry in excused
        )
    ]


def check_ready(body, records, wrapper, *, coverage_records=None):
    """The approval/completion gate for a body carrying the source-trace seal.

    A contract whose criteria cite nothing predates the trace (or a report sealed
    the strict default before the planner engaged it); it validates as before.
    Once any criterion cites, every criterion must, and coverage and survival
    apply in full."""
    criteria = body.get("acceptance_criteria") or []
    if not any(row.get("sources") for row in criteria):
        return
    uncited = [row.get("id", "?") for row in criteria if not row.get("sources")]
    if uncited:
        raise ValueError("Every criterion must cite its source; uncited: " + ", ".join(uncited))
    errors = _coverage_errors(
        body,
        records,
        wrapper["out_of_scope"],
        coverage_records=_coverage_scoped(records if coverage_records is None else coverage_records),
    )
    errors += _survival_errors(
        body, records if coverage_records is None else coverage_records, wrapper["negation_waivers"]
    )
    if errors:
        raise ValueError("The contract no longer traces to the original request: " + "; ".join(errors))


def _verify_review(wrapper):
    review = wrapper["review"]
    if not isinstance(review, dict) or set(review) != REVIEW_KEYS:
        raise ValueError("Invalid source-trace review provenance")
    path, output = Path(review["events"]), Path(review["output"])
    if (
        # A plan sealed before the code-name rename names its reviewing stage the old way (autocode_saved_names).
        saved_names.rename(review["stage"]) not in REVIEW_STAGES
        or path.is_symlink()
        or not path.is_file()
        or util.file_hash(path) != review["events_sha256"]
        or output.is_symlink()
        or not output.is_file()
        or util.file_hash(output) != review["output_sha256"]
    ):
        raise ValueError("Source-trace Plan Reviewer provenance is missing or changed")
    raw = util.read_object(output).get(KEY)
    # A report that names no source_trace seals the strict default (reviewed()).
    return raw if isinstance(raw, dict) else DEFAULT_TRACE


def verify(state: RunState, body, records, *, ready=False):
    """Check a body's source-trace seal against the review that pinned it."""
    wrapper = body.get(KEY)
    if wrapper is None:
        return
    if not isinstance(wrapper, dict) or set(wrapper) != WRAPPER_KEYS or wrapper["version"] != TRACE_VERSION:
        raise ValueError("Invalid source-trace record")
    raw = _verify_review(wrapper)
    out_of_scope = _normalize_entries(raw.get("out_of_scope"), "out_of_scope", records)
    waivers = _normalize_entries(raw.get("negation_waivers"), "negation_waivers", records)
    normalized = {"out_of_scope": out_of_scope, "negation_waivers": waivers}
    if (
        util.digest(normalized) != wrapper["review"]["trace_sha256"]
        or out_of_scope != wrapper["out_of_scope"]
        or waivers != wrapper["negation_waivers"]
    ):
        raise ValueError("Source-trace Plan Reviewer provenance is missing or changed")
    if ready:
        check_ready(body, records, wrapper, coverage_records=_turn_scoped(state, records))


def strict_ready(state: RunState, body, records):
    """``check_ready`` under the strictest trace, the one a review that names no source_trace seals.

    For a draft no Plan Reviewer reads (autocode_fast_lane): every criterion cites, every source sentence is
    covered and no negation drops, with nothing excused. Only a reviewer may loosen this, so a draft that fails it
    is reviewed instead. Seals nothing."""
    check_ready(body, records, DEFAULT_TRACE, coverage_records=_turn_scoped(state, records))


# A report without source_trace seals the strictest judgment: nothing is out of
# scope and no negation may drop. Only the reviewer's pinned output may loosen
# that; the strict generation schema requires the field, so a live reviewer who
# means to excuse something must say so, and a report repair tells it how.
DEFAULT_TRACE: dict[str, list] = {"out_of_scope": [], "negation_waivers": []}


def reviewed(state: RunState, body, trace, record, records):
    """Seal the Plan Reviewer's source judgment into the contract body."""
    if record.get("stage") not in REVIEW_STAGES:
        raise ValueError("Only the independent Plan Reviewer can originate a source trace")
    trace = DEFAULT_TRACE if trace is None else trace
    events, output = Path(record.get("events") or ""), Path(record.get("output") or "")
    if events.is_symlink() or not events.is_file():
        raise ValueError("A source trace requires the actual Plan Reviewer execution evidence")
    if output.is_symlink() or not output.is_file():
        raise ValueError("A source trace requires the actual Plan Reviewer report")
    check_citations(body, records)
    out_of_scope = _normalize_entries(trace.get("out_of_scope"), "out_of_scope", records)
    waivers = _normalize_entries(trace.get("negation_waivers"), "negation_waivers", records)
    normalized = {"out_of_scope": out_of_scope, "negation_waivers": waivers}
    result = dict(body)
    result[KEY] = {
        "version": TRACE_VERSION,
        "out_of_scope": out_of_scope,
        "negation_waivers": waivers,
        "review": {
            "stage": record["stage"],
            "events": str(events),
            "events_sha256": util.file_hash(events),
            "output": str(output),
            "output_sha256": util.file_hash(output),
            "trace_sha256": util.digest(normalized),
        },
    }
    # Seal-time coverage: incomplete citations repair before human approval.
    # Pending planner drafts keep the old seal until the next Plan Reviewer pass.
    if any_citations(result):
        check_ready(result, records, result[KEY], coverage_records=_turn_scoped(state, records))
    return result


def prepare(state: RunState, body, origin, record=None):
    """Carry or refuse a source-trace seal the same way brief_acceptance travels."""
    result = dict(body)
    previous = ((state.get("goal_contract") or {}).get("body") or {}).get(KEY)
    supplied = result.get(KEY)
    if supplied == previous:
        return result
    if supplied is None and previous is not None:
        result[KEY] = previous
        return result
    if origin in {"finalize_plan", "plan_finalize", "adaptive_review_approval"}:
        if supplied is not None and (record or {}).get("stage") != supplied["review"]["stage"]:
            raise ValueError("Source-trace observations do not belong to this Plan Reviewer execution")
        return result
    raise ValueError("A Planner, Builder or edited contract cannot replace an independently derived source trace")


def rule(records):
    """The planner/reviewer instruction naming the run's sources, from the prompt fragments.

    Lists ids only. Verbatim source text lives once in the handoff's source_inventory
    so a large program-child brief is not copied into the instruction (#1337).
    """
    return (
        prompts.get("fragments/autoplanner/source-citation-rule.md")
        + "\n"
        + "\n".join(f"  [{row['id']}] kind={row['kind']}" for row in quotable(records))
        + "\n"
    )
