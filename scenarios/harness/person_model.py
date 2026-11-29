"""A scenario's person who holds a hidden specification and answers from it ([person] spec).

``[person] answers`` (harness.person_answers) matches a question by regex, so it can answer only the
questions someone foresaw. To compare two ways of gathering requirements on the same task, the person
must answer whatever either one asks, in its own words: a short brief is what AutoCode is given, and
the full specification is what the person has in mind and the hidden tests check.

``[person] spec`` is that specification. In a live run each question goes to a model playing the person
(``claude -p``, no tools, in an empty directory), told to answer only what is asked, to pick an offered
option when one matches, and to take the recommended default where the specification does not decide.
Requirements' own confirmation is approved unless it states something the specification contradicts;
an omission is not corrected, so the measurement is of what the interview surfaced. In a fake run the
person takes the proposed default, so a rehearsal spends nothing.

The harness drives the CLI and never imports tools/.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile

MODEL = os.environ.get("SCENARIO_PERSON_MODEL", "claude-sonnet-5-5")
TIMEOUT = 180

SYSTEM = """You are playing a software user in an experiment. You wrote only a short request to a coding
assistant, but you have a precise specification in mind (below). The assistant now asks you about it.
Answer as this person would, from the specification only.

Rules:
- Answer only the question asked. Never volunteer details of the specification the question does not ask about.
- When options are offered and one matches the specification, choose it by copying its label exactly.
- When no offered option matches and custom answers are allowed, answer in one or two plain sentences,
  stating only what the specification says about this question.
- When the specification does not decide the question, you do not mind: choose the recommended default
  (or, without one, the option you find most natural) and say basis "default".
- Never mention that you have a specification.

THE SPECIFICATION YOU HAVE IN MIND:
{spec}
"""

CONFIRM = """The assistant restates what it understood and asks you to confirm it. You do not know the code,
so judge only what the restatement says. Approve it unless one of its sentences states a behavior your
specification contradicts (for example it says the first value wins where you want the last). For each such
sentence, quote it and give the replacement for that sentence only. Never add a requirement the restatement
does not mention, even an important one: a missing detail is not a contradiction, and "unchanged" or
"as it is now" about code you have not seen is not a contradiction either.
"""

SCHEMA = {
    "type": "object",
    "properties": {
        "choice": {"type": "string", "description": "an offered option label copied exactly, or empty"},
        "text": {"type": "string", "description": "your own words when no offered option fits, or empty"},
        "basis": {"type": "string", "enum": ["spec", "default"]},
    },
    "required": ["choice", "text", "basis"],
}

CONFIRM_SCHEMA = {
    "type": "object",
    "properties": {
        "approve": {"type": "boolean"},
        "correction": {
            "type": "string",
            "description": "each contradicted sentence quoted with its replacement, or empty",
        },
    },
    "required": ["approve", "correction"],
}


def _ask(spec: str, prompt: str, schema: dict) -> tuple[dict, float]:
    with tempfile.TemporaryDirectory(prefix="scenario-person-") as empty:
        completed = subprocess.run(
            [
                "claude",
                "-p",
                "--model",
                MODEL,
                "--tools",
                "",
                "--strict-mcp-config",
                "--no-session-persistence",
                "--system-prompt",
                SYSTEM.format(spec=spec),
                "--output-format",
                "json",
                "--json-schema",
                json.dumps(schema),
            ],
            input=prompt,
            capture_output=True,
            text=True,
            cwd=empty,
            timeout=TIMEOUT,
            check=False,
        )
    if completed.returncode:
        raise RuntimeError(f"person model failed ({completed.returncode}): {completed.stderr[-500:]}")
    data = json.loads(completed.stdout)
    output = data.get("structured_output")
    if not isinstance(output, dict):
        raise RuntimeError(f"person model returned no structured output: {completed.stdout[-500:]}")
    return output, float(data.get("total_cost_usd") or 0.0)


def _norm(text: str) -> str:
    return " ".join(str(text).split()).strip().strip(".").casefold()


def answer(spec: str, question: dict, *, live: bool) -> dict:
    """``{"answer", "basis", "cost_usd"}`` for one ordinary question."""
    options = [option for option in question.get("options") or [] if isinstance(option, str) and option.strip()]
    default = question.get("proposed_default") or (options[0] if options else "")
    if not live:
        return {"answer": default or "No preference.", "basis": "default", "cost_usd": 0.0}
    prompt = json.dumps(
        {
            "question": question.get("question"),
            "why": question.get("why"),
            "options": options,
            "recommended_default": question.get("proposed_default") or "",
            "custom_answers_allowed": bool(question.get("allow_custom", not options)),
        },
        indent=1,
    )
    output, cost = _ask(spec, prompt, SCHEMA)
    choice = next((option for option in options if _norm(option) == _norm(output.get("choice") or "")), None)
    if choice is not None:
        return {"answer": choice, "basis": output.get("basis") or "spec", "cost_usd": cost}
    text = (output.get("text") or "").strip()
    if text and (not options or question.get("allow_custom", False)):
        return {"answer": text, "basis": output.get("basis") or "spec", "cost_usd": cost}
    # An option the CLI would refuse: take the recommendation, and say so in the record.
    return {"answer": default or text or "No preference.", "basis": "default_fallback", "cost_usd": cost}


def confirm(spec: str, question: dict, *, live: bool) -> dict:
    """``{"correction", "cost_usd"}`` for Requirements' confirmation; an empty correction approves."""
    if not live:
        return {"correction": "", "cost_usd": 0.0}
    prompt = CONFIRM + "\n" + json.dumps({"understood": question.get("question"), "why": question.get("why")}, indent=1)
    output, cost = _ask(spec, prompt, CONFIRM_SCHEMA)
    correction = "" if output.get("approve") else (output.get("correction") or "").strip()
    return {"correction": correction, "cost_usd": cost}
