"""Exercise the offline provider with the same packets and schemas as the runner."""

import copy
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import autocode_adaptive_planning as adaptive
import autocode_report_edits as report_edits
import autocode_stuck_job as stuck_job
from autocode_util import model_output_schema, validate_schema
from units import autoplanner

PROVIDER = Path(__file__).resolve().parents[1] / "tools" / "live_fixture_provider.py"


class LiveFixtureProviderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.workspace = Path(temp.name)

    def report(self, handoff, *, schema_file=None, prompt_schema=None):
        output = self.workspace / "answer.json"
        argv = [sys.executable, str(PROVIDER), "-o", str(output)]
        if schema_file is not None:
            argv.extend(["--output-schema", str(schema_file)])
        prompt = "Write the stage report."
        if prompt_schema is not None:
            prompt += "\nTOOL OUTPUT CONTRACT\nReturn one JSON object.\n" + json.dumps(prompt_schema)
        prompt += "\nCURRENT HANDOFF DATA\n" + json.dumps(handoff)
        result = subprocess.run(argv, cwd=self.workspace, input=prompt, text=True, capture_output=True, timeout=30)
        self.assertEqual(0, result.returncode, result.stderr)
        return json.loads(output.read_text(encoding="utf-8"))

    def test_ac1_fixture_traces_feedback_rows_from_the_packet(self):
        ids = ["R1", "R2", "R3", "R4", "R6", "feedback-7f3a"]
        requirements = (
            "Print Hello, NAME for one nonempty name and exit 0",
            "Reject no-arg and two-arg usage with exit 2",
            "Python standard library only",
            "Provide deterministic greeting tests",
            "Use greet.py as the entry point",
            "Sort by date instead",
        )
        rows = [
            {"requirement_id": rid, "requirement": requirement, "source_quote": requirement}
            for rid, requirement in zip(ids, requirements, strict=True)
        ]
        for stage in ("draft_plan", "revise_plan"):
            with self.subTest(stage=stage):
                trace = self.report({"stage": stage, "requirement_trace_rows": rows})["requirement_trace"]
                self.assertCountEqual(ids, [row["requirement_id"] for row in trace])
                by_id = {row["requirement_id"]: row for row in trace}
                self.assertEqual("Print Hello, NAME for one nonempty name and exit 0", by_id["R1"]["evidence"])
                for rid in ("R6", "feedback-7f3a"):
                    self.assertEqual({"requirement_id": rid, "disposition": "covered", "evidence": "C1"}, by_id[rid])

    def test_ac2_fixture_fills_fields_its_schema_requires(self):
        investigator_schema = model_output_schema(stuck_job.SCHEMA)
        investigator_file = self.workspace / "investigator-schema.json"
        investigator_file.write_text(json.dumps(investigator_schema), encoding="utf-8")
        state = {
            "settings": {adaptive.SETTING: True, "roles": {"requirements": {}}},
            "brief_feedback": [
                {"id": "feedback-7f3a", "text": "Sort by date instead", adaptive.FEEDBACK: {"requirements_handoff": ""}}
            ],
        }
        base = autoplanner.SCHEMAS["draft_plan"]
        draft_schema = adaptive.report_schema(state, "draft_plan", base, base["properties"]["contract"])
        draft_file = self.workspace / "draft-schema.json"
        draft_file.write_text(json.dumps(model_output_schema(draft_schema)), encoding="utf-8")

        with self.subTest(transport="Investigator --output-schema"):
            report = self.report({"stage": "investigate_stuck"}, schema_file=investigator_file)
            validate_schema(report, investigator_schema)
            self.assertEqual({"file": "", "find": "", "replace": ""}, report["counterexample"])
            self.assertEqual([], report["project_notes"])
            self.assertEqual("pause", report["recommendation"])

        draft = self.report({"stage": "draft_plan"}, schema_file=draft_file)
        with self.subTest(transport="Planner --output-schema"):
            self.assertEqual("", draft["requirements_rerun"])
            self.assert_fixture_trace(draft)

        with self.subTest(transport="Planner repair envelope"):
            rejected = {key: value for key, value in draft.items() if key != "requirements_rerun"}
            rejected_path = self.workspace / "rejected-draft.json"
            rejected_bytes = json.dumps(rejected).encode("utf-8")
            rejected_path.write_bytes(rejected_bytes)
            source = {
                "path": str(rejected_path),
                "format": "json",
                "content": rejected,
                "sha256": hashlib.sha256(rejected_bytes).hexdigest(),
            }
            offered = report_edits.prepare(draft_file, source, "draft_plan")
            wire_schema = json.loads(Path(offered).read_text(encoding="utf-8"))
            self.assertEqual(2, len(wire_schema["properties"]["repair_report"]["anyOf"]))
            repaired = self.report(
                {
                    "stage": "draft_plan_report_repair",
                    "report_repair": True,
                    "original": {"stage": "draft_plan"},
                    "rejected_report": source,
                },
                schema_file=offered,
            )
            expanded = report_edits.expand(
                repaired, {"schema": str(offered), "report_only": True, "stage": "draft_plan_report_repair"}
            )
            required = report_edits.validation_schema(wire_schema)["required"]
            self.assertFalse(set(required) - expanded.keys())
            self.assertEqual("", expanded["requirements_rerun"])
            self.assert_fixture_trace(expanded)
            self.assertEqual(draft["requirement_trace"], expanded["requirement_trace"])

        with self.subTest(transport="Investigator prompt contract"):
            prompt_schema = copy.deepcopy(investigator_schema)
            prompt_schema["properties"]["made_up_count"] = {"type": "integer"}
            prompt_schema["required"].append("made_up_count")
            report = self.report({"stage": "investigate_stuck"}, prompt_schema=prompt_schema)
            self.assertEqual(0, report["made_up_count"])
            validate_schema(report, prompt_schema)

    def assert_fixture_trace(self, report):
        self.assertEqual(
            {
                "R1": "Print Hello, NAME for one nonempty name and exit 0",
                "R2": "Reject no-arg and two-arg usage with exit 2",
                "R3": "Python standard library only",
                "R4": "C1",
            },
            {row["requirement_id"]: row["evidence"] for row in report["requirement_trace"]},
        )

    def wire_file(self, stage):
        path = self.workspace / f"{stage}-wire.json"
        path.write_text(json.dumps(model_output_schema(autoplanner.SCHEMAS[stage])), encoding="utf-8")
        return path

    def test_stage_ledger_defaults_survive_the_generic_schema_fill(self):
        report = self.report({"stage": "requirements_gather"}, schema_file=self.wire_file("requirements_gather"))
        audit = report["ambiguity_audit"]
        self.assertTrue(audit)
        for name, entry in audit.items():
            with self.subTest(field=name):
                self.assertFalse(entry["status"] == "specified_in_source" and not entry["refs"])

    def test_nullable_required_properties_default_to_null(self):
        import autocode_git_delivery_policy as git_delivery

        report = self.report({"stage": "draft_plan"}, schema_file=self.wire_file("draft_plan"))
        self.assertIsNone(report["contract"]["git_delivery"])
        git_delivery.requirement(report["contract"])

    def test_amendment_before_output_marker_is_not_duplicated(self):
        patched = self.workspace / "codex_fixture.py"
        marker = '    output = Path(sys.argv[sys.argv.index("-o") + 1])'
        amendment = (
            "    feedback_rows = [row for row in data.get('requirement_trace_rows', [])\n"
            "                     if row.get('source_quote') == 'Keep the same scope.']\n"
            "    if stage == 'draft_plan' and feedback_rows:\n"
            "        report['requirements_rerun'] = ''\n"
            "        report['requirement_trace'].extend(\n"
            "            _trace((row['requirement_id'], 'Python standard library only'))[0] for row in feedback_rows)\n"
        )
        source = PROVIDER.read_text(encoding="utf-8")
        self.assertIn(marker, source)
        patched.write_text(source.replace(marker, amendment + marker, 1), encoding="utf-8")
        output = self.workspace / "amended.json"
        handoff = {
            "stage": "draft_plan",
            "requirement_trace_rows": [
                {"requirement_id": "R1", "requirement": "Greet", "source_quote": "Greet"},
                {
                    "requirement_id": "feedback-85b744",
                    "requirement": "Keep the same scope.",
                    "source_quote": "Keep the same scope.",
                },
            ],
        }
        result = subprocess.run(
            [sys.executable, str(patched), "-o", str(output)],
            cwd=self.workspace,
            input="Write the stage report.\nCURRENT HANDOFF DATA\n" + json.dumps(handoff),
            text=True,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(0, result.returncode, result.stderr)
        trace = json.loads(output.read_text(encoding="utf-8"))["requirement_trace"]
        ids = [row["requirement_id"] for row in trace]
        self.assertEqual(len(ids), len(set(ids)), trace)
        by_id = {row["requirement_id"]: row["evidence"] for row in trace}
        self.assertEqual("Python standard library only", by_id["feedback-85b744"])
