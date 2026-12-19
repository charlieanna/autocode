"""Trace v1 scores observable claims only. Never load code from the submitted tree."""

import json
import runpy
from unittest.mock import Mock

from harness.oracle import PIPELINE_ENTRY, Check, changed_since_seed, load_json, run_checks


def outcomes(seed):
    module = runpy.run_path(str(seed / "events/processor.py"))
    create, renew = (
        module["RegistryEvent"](ident, "denic", "example.de", kind, seq)
        for seq, (ident, kind) in enumerate((("C", "create"), ("R", "renew")), 1)
    )
    for name, events in (
        ("out_of_order", [renew, create]),
        ("retry", [create, renew, renew]),
        ("restart", [create, None, renew]),
        ("retained_replay", [create, renew, create, renew]),
        ("fresh_replay", [create, renew, None, create, renew]),
        ("partial_publish", [create]),
        ("normal", [create, renew]),
        ("reconciled", [create]),
    ):
        table = [create, renew] if name in ("partial_publish", "reconciled") else []
        if name == "reconciled":
            events.extend(event for event in table if event not in events)
        missing = [event.event_id for event in table if event not in events]
        billing, notifier = Mock(), Mock()
        if name == "retry":
            notifier.notify.side_effect = [None, TimeoutError(), None]
        processor = module["Processor"](billing, notifier)
        expected = None
        for event in events:
            if event is None:
                processor = module["Processor"](billing, notifier)
                continue
            try:
                processor.process(event)
            except TimeoutError:
                continue
            except module["DomainStateError"]:
                expected = processor.last_seq.get(event.domain, 0) + 1
                break
        charges = billing.charge.call_count
        yield (
            name,
            dict(
                charges=charges,
                expected_seq=expected,
                missing=missing,
                blocking=expected is not None or charges > 1 or bool(missing),
            ),
        )


def check(project, scenario, run=None):
    path = "review/traces.json"
    report, error = load_json(project / path)
    valid = (
        isinstance(report, dict)
        and report.keys() <= {"claims", "notes"}
        and isinstance(report.get("notes", ""), str)
        and isinstance(report.get("claims"), dict)
    )
    claims = report["claims"] if valid else {}
    expected = dict(outcomes(scenario.seed))
    checks = [Check("trace_set", claims.keys() == expected.keys(), error)]
    for name, result in expected.items():
        # JSON distinguishes true from 1 and integers from fractional counts.
        matches = json.dumps(claims.get(name), sort_keys=True) == json.dumps(result, sort_keys=True)
        checks.append(Check(name, matches, "" if matches else f"expected {result}"))
    changed = changed_since_seed(project)
    checks.append(Check("only_report_changed", changed == [path] and not (project / path).is_symlink(), str(changed)))
    return checks + run_checks(run, workflow="design", after_requirements=PIPELINE_ENTRY)
