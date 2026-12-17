"""A scenario's person: answers by topic, for questions whose ids a live model chooses itself.

``[fake] answers`` names questions by id, which only a scripted model's questions have in advance,
so a live run could only ever take AutoCode's proposed default and an oracle could not tell whether
the person's own decision, where it differs from that default, reached the delivered code. A
``[person]`` table answers by what a question is about instead, in fake and live runs alike:

    [[person.answers]]
    match = "duplicate|repeated|same key|conflict"   # regex, searched in the question's text
    choose = "last|later|override"                    # regex, picks the first offered option it finds
    answer = "The last file's value wins."            # free text: a question without options, or a correction

A question with ``options`` takes exactly one of those labels or its ``proposed_default``
(docs/task-run.md, needs ``answer``), so ``choose`` picks among the labels the view offers and the
driver never types text the CLI would refuse. A question without options takes ``answer``. Requirements'
own "does this match what you want" confirmation (``requirements-review-*``) is answered with the
``answer`` texts of every entry it mentions that has not yet been applied, so the person corrects a
listed assumption once instead of approving it; with none it is approved as before.

The harness drives the CLI and never imports tools/; this module is pure and reads nothing.
"""

from __future__ import annotations

import re

KEYS = {"match", "choose", "reject", "answer", "turns"}


def parse(scenario_id: str, table: object) -> tuple[dict, ...]:
    """The validated ``[person] answers`` entries, in order; empty when the scenario declares none."""
    if table is None:
        return ()
    if not isinstance(table, dict) or set(table) - {"answers", "spec"}:
        raise ValueError(f"{scenario_id}: [person] holds only an answers list and a spec")
    if "spec" in table and "answers" not in table:
        return ()  # a person who answers from a hidden specification (harness.person_model)
    entries = table.get("answers", [])
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"{scenario_id}: [person] answers is a nonempty list of {{match, choose, answer}}")
    parsed = []
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) - KEYS or not {"match", "answer"} <= set(entry):
            raise ValueError(
                f"{scenario_id}: each [person] answers entry has match, answer and optional choose, reject, turns"
            )
        for key in ("match", "choose", "reject", "answer"):
            if key in entry and not (isinstance(entry[key], str) and entry[key].strip()):
                raise ValueError(f"{scenario_id}: [person] answers values are nonempty strings")
        if "turns" in entry:
            turns = entry["turns"]
            if not isinstance(turns, list) or not turns or not all(type(n) is int and n >= 1 for n in turns):
                raise ValueError(f"{scenario_id}: [person] answers turns is a nonempty list of positive integers")
        for key in ("match", "choose", "reject"):
            if key in entry:
                try:
                    re.compile(entry[key])
                except re.error as error:
                    raise ValueError(f"{scenario_id}: [person] answers {key} {entry[key]!r}: {error}") from None
        parsed.append({**entry, **({"turns": tuple(entry["turns"])} if "turns" in entry else {})})
    return tuple(parsed)


def _active(entry: dict, turn: int | None) -> bool:
    allowed = entry.get("turns")
    return not allowed or (1 if turn is None else turn) in allowed


def _matches_choice(entry: dict, text: str) -> bool:
    choose = entry.get("choose")
    if not choose or not re.search(choose, text, re.I):
        return False
    reject = entry.get("reject")
    return not (reject and re.search(reject, text, re.I))


def _text(question: dict, *, include_options: bool = False) -> str:
    parts = [str(question.get(key) or "") for key in ("question", "why")]
    if include_options:
        parts.extend(str(option) for option in question.get("options") or [] if isinstance(option, str))
        if isinstance(question.get("proposed_default"), str):
            parts.append(question["proposed_default"])
    return " ".join(parts)


def entry_for(entries, question: dict, *, turn: int | None = None) -> dict | None:
    """The first active entry matching question/why, falling back to options/default only if none matched."""
    active = [entry for entry in entries if _active(entry, turn)]
    direct = _text(question, include_options=False)
    found = next((entry for entry in active if re.search(entry["match"], direct, re.I)), None)
    if found is not None:
        return found
    broad = _text(question, include_options=True)
    return next((entry for entry in active if re.search(entry["match"], broad, re.I)), None)


def answer_for(entries, question: dict, *, turn: int | None = None) -> str | None:
    """The person's answer to an ordinary question, or None when no entry is about it.

    With options: the first offered label ``choose`` finds without matching ``reject`` (``answer`` when
    it is itself a label, or ``proposed_default`` when it matches); when none matches, ``answer`` if the
    question accepts custom text (``allow_custom``), else None so the caller never types a refused answer.
    Without options: ``answer``.
    """
    entry = entry_for(entries, question, turn=turn)
    if entry is None:
        return None
    options = [option for option in question.get("options") or [] if isinstance(option, str) and option.strip()]
    if not options:
        return entry["answer"]
    if entry["answer"] in options or entry["answer"] == question.get("proposed_default"):
        return entry["answer"]
    if entry.get("choose"):
        chosen = next((option for option in options if _matches_choice(entry, option)), None)
        if chosen is not None:
            return chosen
        default = question.get("proposed_default")
        if isinstance(default, str) and default.strip() and _matches_choice(entry, default):
            return default
    return entry["answer"] if question.get("allow_custom") is True else None


def corrections_for(entries, question: dict, applied: set[int], *, turn: int | None = None) -> tuple[list[int], str]:
    """For a Requirements confirmation: the unapplied entries it mentions and the person's correction.

    An entry whose line in the confirmation already says the person's choice (its ``choose`` is
    found on a line ``match`` is found on without matching ``reject``) agrees with what Requirements
    understood: it counts as applied with no correction, so a confirmation that already has it right
    is approved.
    """
    lines = [line for line in re.split(r"\n|(?<=[.;])\s+", _text(question)) if line.strip()]
    hits, agreed = [], []
    for number, entry in enumerate(entries):
        if number in applied or not _active(entry, turn):
            continue
        mentioned = [line for line in lines if re.search(entry["match"], line, re.I)]
        if not mentioned:
            continue
        if any(_matches_choice(entry, line) for line in mentioned):
            agreed.append(number)
        else:
            hits.append(number)
    return [*hits, *agreed], " ".join(entries[number]["answer"] for number in hits)
