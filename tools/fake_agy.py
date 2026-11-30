#!/usr/bin/env python3
"""Offline Antigravity CLI (``agy``) for end-to-end tests of the built-in agy provider; never contacts a model.

A test copies this file to ``fixture-bin/agy`` beside ``codex`` (``fake_codex.py``) and
``goal_fixtures.py``. A headless stage call (``--input-format stream-json --output-format stream-json``)
reads one JSON ``user`` event from stdin, runs the scripted Codex fixture for the stage, and answers in
Antigravity CLI 1.5.20's ``stream-json`` shapes: an ``init`` row, ``step_update`` rows for tools (with
``run_command``'s real exit-code header and ``read_file``) and assistant response, and one ``result`` row
carrying ``structured_output`` and token usage.

``agy --version`` and ``agy models`` answer as Antigravity CLI does. Every invocation appends
``{"argv", "cwd", "env_names"}`` (names, never values; a stage call adds the first characters of its
prompt as ``prompt_head``) to ``$AUTOCODE_FIXTURE_AGY_LOG``.

Knobs:
  AUTOCODE_FIXTURE_AGY_VERSION     the ``--version`` text (default ``1.5.20``)
  AUTOCODE_FIXTURE_AGY_SIGNED_OUT  set non-empty to fail ``agy models`` with ``Please sign in``
  AUTOCODE_FIXTURE_AGY_MODELS      comma-separated raw model slugs to print from ``agy models``
  AUTOCODE_FIXTURE_AGY_FENCE       stage name whose report comes as fenced text without ``structured_output``
"""

import json
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

ARGS = sys.argv[1:]
DEFAULT_SLUGS = (
    ("gemini-4-neon-xhigh", "Gemini 4 Neon (XHigh)"),
    ("gemini-4-neon-high", "Gemini 4 Neon (High)"),
    ("gemini-4-neon-medium", "Gemini 4 Neon (Medium)"),
    ("gemini-4-neon-low", "Gemini 4 Neon (Low)"),
    ("gemini-4-carbon-high", "Gemini 4 Carbon (High)"),
    ("gemini-4-carbon-medium", "Gemini 4 Carbon (Medium)"),
    ("gemini-4-carbon-low", "Gemini 4 Carbon (Low)"),
    ("gemini-4-hydrogen-xhigh", "Gemini 4 Hydrogen (XHigh)"),
    ("gemini-4-hydrogen-high", "Gemini 4 Hydrogen (High)"),
    ("gemini-4-hydrogen-medium", "Gemini 4 Hydrogen (Medium)"),
    ("gemini-4-hydrogen-low", "Gemini 4 Hydrogen (Low)"),
    ("gemini-pro-orchestrator-neon", "Orchestrator (Neon)"),
    ("claude-opus-5-5-medium", "Claude Opus 5.5 (Medium)"),
)


def record(**extra):
    if os.environ.get("AUTOCODE_FIXTURE_AGY_LOG"):
        entry = {"argv": ARGS, "cwd": os.getcwd(), "env_names": sorted(os.environ), **extra}
        with open(os.environ["AUTOCODE_FIXTURE_AGY_LOG"], "a", encoding="utf-8") as log:
            log.write(json.dumps(entry) + "\n")


def emit(row):
    print(json.dumps(row, separators=(",", ":")), flush=True)


if "stream-json" not in ARGS:
    record()
    if ARGS == ["--version"]:
        print(os.environ.get("AUTOCODE_FIXTURE_AGY_VERSION", "1.5.20"))
        raise SystemExit(0)
    if ARGS[:1] == ["models"]:
        if os.environ.get("AUTOCODE_FIXTURE_AGY_SIGNED_OUT"):
            sys.stderr.write(
                "Error: Please sign in to view available models. Launch the CLI without arguments to sign in.\n"
            )
            raise SystemExit(1)
        custom = [s.strip() for s in os.environ.get("AUTOCODE_FIXTURE_AGY_MODELS", "").split(",") if s.strip()]
        listed_rows = [(slug, slug) for slug in custom] if custom else list(DEFAULT_SLUGS)
        sys.stderr.write("Fetching available models...\n")
        for slug, label in listed_rows:
            print(f"{slug}\t{label}")
        raise SystemExit(0)
    sys.stderr.write(f"fake agy: unexpected arguments {ARGS}\n")
    raise SystemExit(2)

model = ARGS[ARGS.index("--model") + 1]
schema_path = ARGS[ARGS.index("--json-schema") + 1] if "--json-schema" in ARGS else None
if schema_path:
    # Mimic Gemini's function-declaration check: empty strings inside enum fail with HTTP 400.
    def _has_empty_enum(node):
        if isinstance(node, list):
            return any(_has_empty_enum(item) for item in node)
        if isinstance(node, dict):
            enum = node.get("enum")
            if isinstance(enum, list) and any(item == "" for item in enum):
                return True
            return any(_has_empty_enum(value) for value in node.values())
        return False

    loaded = json.loads(Path(schema_path).read_text(encoding="utf-8"))
    if _has_empty_enum(loaded):
        emit(
            {
                "event": "result",
                "result": {
                    "conversation_id": "",
                    "status": "ERROR",
                    "response": "",
                    "error": "INVALID_ARGUMENT: enum[0]: cannot be empty",
                    "duration_seconds": 0.1,
                    "num_turns": 0,
                    "usage": {
                        "input_tokens": 0,
                        "output_tokens": 0,
                        "thinking_tokens": 0,
                        "cache_read_tokens": 0,
                        "total_tokens": 0,
                    },
                },
            }
        )
        raise SystemExit(1)

raw_in = sys.stdin.read().strip()
msg = json.loads(raw_in.splitlines()[0])
assert msg.get("event") == "user", f"expected user stream-json event, got {msg!r}"
prompt = (msg.get("message") or {}).get("content") or ""
record(prompt_head=prompt[:120])
assert "ANTIGRAVITY CLI OUTPUT CONTRACT" in prompt, "the stage prompt carries the provider's output contract"
_, _, packet = prompt.partition("\nCURRENT HANDOFF DATA\n")
data = json.loads(packet)
stage = data.get("stage") or ""
conv_id = str(uuid.uuid4())
emit(
    {
        "event": "init",
        "conversation_id": conv_id,
        "init": {"model": model, "cwd": os.getcwd(), "permission_mode": "always-proceed"},
    }
)
emit(
    {
        "event": "step_update",
        "step_update": {"conversation_id": conv_id, "step_index": 0, "state": "DONE", "step_type": "user_input"},
    }
)

with tempfile.TemporaryDirectory() as temp:
    schema_file = Path(schema_path) if schema_path else Path(temp) / "schema.json"
    if not schema_path:
        schema_file.write_text("{}")
    report = Path(temp) / "report.json"
    command = [sys.executable, str(Path(__file__).with_name("codex")), "exec", "--output-schema", str(schema_file)]
    command += ["-o", str(report), "--model", model, "-"]
    codex = subprocess.run(command, input=prompt, text=True, capture_output=True)
    rows = [json.loads(line) for line in codex.stdout.splitlines() if line.strip().startswith("{")]
    if codex.returncode:
        said = next(
            (
                str((row.get("error") or {}).get("message") or row.get("message"))
                for row in rows
                if row.get("type") == "error"
            ),
            codex.stderr.strip() or "fixture failure",
        )
        emit(
            {
                "event": "result",
                "result": {
                    "conversation_id": conv_id,
                    "status": "ERROR",
                    "response": "",
                    "error": said,
                    "duration_seconds": 0.1,
                    "num_turns": 1,
                    "usage": {
                        "input_tokens": 0,
                        "output_tokens": 0,
                        "thinking_tokens": 0,
                        "cache_read_tokens": 0,
                        "total_tokens": 0,
                    },
                },
            }
        )
        raise SystemExit(1)
    report_text = report.read_text(encoding="utf-8")

commands = [
    row["item"]
    for row in rows
    if row.get("type") == "item.completed" and row["item"].get("type") == "command_execution"
]
step = 1
for index, item in enumerate(commands):
    ec = item.get("exit_code")
    out = item.get("aggregated_output") or ""
    header = (
        f"Created At: 2026-11-29T18:00:00-08:00\nCompleted At: 2026-11-29T18:00:00-08:00\n"
        f"Command exited with code {ec if type(ec) is int else 0}.\n\n"
    )
    formatted = header + (f"Command output:\n{out}" if out else "No output from the command.")
    emit(
        {
            "event": "step_update",
            "step_update": {
                "conversation_id": conv_id,
                "step_index": step,
                "state": "ACTIVE",
                "step_type": "tool",
                "tool_name": "run_command",
                "tool_info": {"name": "run_command", "parameters": {"CommandLine": item["command"]}},
            },
        }
    )
    emit(
        {
            "event": "step_update",
            "step_update": {
                "conversation_id": conv_id,
                "step_index": step,
                "state": "DONE",
                "step_type": "tool",
                "tool_name": "run_command",
                "duration_seconds": 0.05,
                "tool_info": {
                    "name": "run_command",
                    "parameters": {"CommandLine": item["command"]},
                    "output": formatted,
                },
            },
        }
    )
    # The translator numbers these run_command calls item_0, item_1, ... (nothing is emitted before them).
    report_text = report_text.replace(f'"event:{item["id"]}"', f'"event:item_{index}"')
    step += 1

report_value = json.loads(report_text)
text = json.dumps(report_value)
fenced = os.environ.get("AUTOCODE_FIXTURE_AGY_FENCE") == stage
if fenced:
    text = "```json\n" + json.dumps(report_value, indent=2) + "\n```"
emit(
    {
        "event": "step_update",
        "step_update": {
            "conversation_id": conv_id,
            "step_index": step,
            "state": "ACTIVE",
            "step_type": "agent_response",
            "text_delta": text[: len(text) // 2],
        },
    }
)
emit(
    {
        "event": "step_update",
        "step_update": {
            "conversation_id": conv_id,
            "step_index": step,
            "state": "DONE",
            "step_type": "agent_response",
            "text_delta": text[len(text) // 2 :],
            "duration_seconds": 0.2,
        },
    }
)
result = {
    "conversation_id": conv_id,
    "status": "SUCCESS",
    "response": text + "\n",
    "duration_seconds": 0.3,
    "num_turns": 1,
    "usage": {
        "input_tokens": 60,
        "output_tokens": 30,
        "thinking_tokens": 10,
        "cache_read_tokens": 40,
        "total_tokens": 90,
    },
}
if not fenced:
    result["structured_output"] = report_value
emit({"event": "result", "result": result})
