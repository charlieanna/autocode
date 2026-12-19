"""The scenario catalog: one directory per scenario under ``scenarios/catalog/``.

    <id>/scenario.toml   title, category, requirements, fake-mode check, budgets, expected outcome,
                         and optional [[turn]] follow-up messages
    <id>/brief.md        the request given to AutoCode, verbatim
    <id>/seed/           starting project, committed before the run (optional)
    [seed] in scenario.toml  instead of seed/: a whole real repository at a pinned commit (harness/pinned_seed.py)
    <id>/oracle.py       check(project, scenario[, run]) -> list[Check], and optionally
                         diagnosis(project, run) -> dict, scored apart from the run verdict
    <id>/reference/      overlay that makes a correct solution (optional)
    <id>/broken/<name>/  overlays that look plausible but are wrong (optional)
    <id>/hidden/         files only the oracle sees (optional)

A scenario.toml may also declare a ``[hybrid]`` route (harness/hybrid.py): the stages a hybrid run scripts with
the fake provider and its fault while every other stage runs live.
"""

from __future__ import annotations

import importlib.util
import shutil
import string
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import person_answers, pinned_seed

CATALOG = Path(__file__).resolve().parent.parent / "catalog"
# The kind of engineering job. The first eight change or create code; the next
# four are read-only jobs whose deliverable is a report (README, "Workflows");
# a conversation moves one run between several of them, turn by turn.
CATEGORIES = (
    "bugfix",
    "feature",
    "greenfield",
    "port",
    "parallel",
    "architecture",
    "figma",
    "system",
    "review",
    "design",
    "discuss",
    "investigate",
    "conversation",
    "components",
    "conformance",
)
# How a correct run ends: with completion, with a stop (a blocker or a question
# the user must answer), or either.
EXPECTED = ("complete", "stop", "any")
KEYS = {
    "title",
    "brief",
    "category",
    "requires",
    "fake",
    "run",
    "turn",
    "hybrid",
    "brief_from",
    "components",
    "setup",
    "conformance",
    "seed",
    "person",
}
RUN_KEYS = {"max_steps", "timeout_minutes", "expected", "known_failure", "requires_stages"}
FAKE_KEYS = {
    "check",
    "flags",
    "fault",
    "live_investigator",
    "probe",
    "milestones",
    "criteria",
    "supersedes",
    "turn_paths",
    "answers",
    "acknowledge",
    "plan_review_call_limit",
}
# [fake] acknowledge is served by the single-run driver (harness/driver.py); these categories drive runs otherwise.
ACKNOWLEDGE_UNSERVED = ("components", "conformance")
# [hybrid] scripted: stages whose every call the fake provider answers in a hybrid run; first_attempt: stages
# whose first call it answers (later attempts, such as a repair Builder, are live).
HYBRID_KEYS = {"scripted", "first_attempt"}
# [conformance] (category "conformance" only): what the person does while a stage runs, at the moment
# the status view shows it (harness/conformance.py). Each names the stage code name the scripted
# provider holds and the job name the view shows for it.
CONFORMANCE_MOMENTS = {"interrupt": {"stage", "job", "after_failed"}, "feedback": {"stage", "job", "text"}}
# A follow-up turn is said to the same run once it completed: ``--follow-up``
# continues only a finished run (docs/cli.md, "Waiting or finished"). A waiting,
# paused or blocked run refuses it, so a turn after "stop" or a "needs:<kind>"
# could never be said; a job whose report asks questions completes, and the
# next turn is the reply.
TURN_AFTER = ("complete",)
TURN_KEYS = {"after", "say", "report", "report_kind", "if_different"}
REPORT_KINDS = ("findings", "design_review")
IF_DIFFERENT_KEYS = {"field", "expected", "replace", "with"}
IF_DIFFERENT_FIELDS = {"report", "actual"}


@dataclass(frozen=True)
class Turn:
    after: str
    say: str
    report: str = ""
    report_kind: str = ""
    if_different: dict | None = None


@dataclass(frozen=True)
class Scenario:
    id: str
    dir: Path
    title: str
    category: str
    brief: str
    requires: tuple[str, ...]
    fake_check: str | None
    max_steps: int
    timeout_minutes: int
    expected: str = "complete"
    # Why AutoCode is known not to pass this scenario yet. A verdict other than
    # PASS is reported but does not fail the suite; a PASS says to remove the key.
    known_failure: str = ""
    # [fake] extras: CLI flags added to the scripted run, a named scripted fault
    # (scenarios/harness/fake_codex.py), and whether the scripted run still makes a
    # real model call (then it needs --i-authorize-live-model-spend, or is skipped).
    fake_flags: tuple[str, ...] = ()
    fake_fault: str = ""
    fake_live_calls: bool = False
    fake_probe: str = ""  # exits 0 while the seed's bug is present: the runner checks the scripted reproduction
    # A finite starting allowance in an isolated public user config, never a pause-time grant.
    fake_plan_review_call_limit: int | None = None
    # Follow-up messages, in order, each said to the same run (issue #51).
    turns: tuple[Turn, ...] = ()
    # Model stages the scenario exists to exercise. A run that never reaches one is
    # NOT_EXERCISED rather than passed: it says nothing about that stage.
    requires_stages: tuple[str, ...] = ()
    # [fake] milestones: multi-milestone scenarios (parallel-diamond) declare
    # each milestone's id, dependencies, owned paths and verify command so the
    # scripted provider can rehearse parallel scheduling without model spend.
    fake_milestones: tuple[dict, ...] = ()
    fake_criteria: dict = field(default_factory=dict)
    # [fake] supersedes: {criterion_id = [{file, test}]}, the original tests the scripted plan's criterion
    # replaces because they assert the bug (#2748).
    fake_supersedes: dict = field(default_factory=dict)
    # [fake] turn_paths: in a conversation the solution is the end state of every turn; entry i lists
    # the solution path prefixes the scripted model delivers in turn i (0 = the brief).
    fake_turn_paths: tuple[tuple[str, ...], ...] = ()
    # [fake] answers: {question_id = answer} the person gives explicitly, for a question the driver
    # never answers by default (an AutoResolver stop such as a quota question, ``route-tester``).
    fake_answers: tuple[tuple[str, str], ...] = ()
    # [fake] acknowledge: {PAUSED_STATUS = [flags...]} the person types with --resume-paused to continue a pause
    # the driver never continues by default, such as a cost cap (PAUSED_COST_LIMIT, #721); each once per run.
    fake_acknowledge: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # [person] answers: the person's answers by what a question is about (harness.person_answers), given in
    # fake and live runs alike, so a live model's own question ids still get the person's decision.
    person_answers: tuple[dict, ...] = ()
    # [person] spec: the full specification a person answers from (harness.person_model); "" when none.
    person_spec: str = ""
    # [hybrid]: the stages a hybrid run (run --hybrid) scripts; empty when the scenario declares no route.
    hybrid_scripted: tuple[str, ...] = ()
    hybrid_first_attempt: tuple[str, ...] = ()
    components_architecture: str = ""
    # [conformance] (category "conformance" only): the person's own moments, run by harness/conformance.py.
    conformance: dict = field(default_factory=dict)
    # [setup] npm: install the catalog's pinned lock before execution, never from a test command.
    npm_setup: bool = False
    go_setup: bool = False
    # [seed]: a real repository at a pinned commit stands in for seed/ (#2944).
    seed_source: pinned_seed.PinnedSeed | None = None

    @property
    def seed(self) -> Path:
        """The starting project: seed/, or the pinned repository's files (fetched once, then cached).
        Raises pinned_seed.SeedUnavailable when the pinned source cannot be fetched; ``missing_tools``
        reports that first wherever a scenario may be skipped."""
        if self.seed_source is not None:
            return pinned_seed.tree(self.seed_source)
        return self.dir / "seed"

    @property
    def reference(self) -> Path | None:
        path = self.dir / "reference"
        return path if path.is_dir() else None

    @property
    def broken(self) -> list[Path]:
        root = self.dir / "broken"
        return sorted(path for path in root.iterdir() if path.is_dir()) if root.is_dir() else []

    def missing_tools(self) -> list[str]:
        missing = [requirement for requirement in self.requires if not _available(requirement)]
        if self.seed_source is not None:
            try:
                pinned_seed.tree(self.seed_source)
            except pinned_seed.SeedUnavailable as error:
                missing.append(f"its pinned seed ({error})")
        return missing

    def oracle(self):
        return self._oracle_module().check

    def diagnosis(self):
        """The oracle's optional ``diagnosis(project, run)``, or None (scenarios/README.md, "Diagnosis")."""
        return getattr(self._oracle_module(), "diagnosis", None)

    def _oracle_module(self):
        spec = importlib.util.spec_from_file_location(f"oracle_{self.id.replace('-', '_')}", self.dir / "oracle.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


def _available(requirement: str) -> bool:
    """A tool on PATH, or ``tool:module``: a Python module that interpreter imports (a project's test dependency)."""
    tool, _, module = requirement.partition(":")
    if shutil.which(tool) is None:
        return False
    if not module:
        return True
    try:
        return subprocess.run([tool, "-c", f"import {module}"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def load(scenario_id: str) -> Scenario:
    root = CATALOG / scenario_id
    if not (root / "scenario.toml").is_file():
        known = ", ".join(path.name for path in _dirs())
        raise ValueError(f"unknown scenario {scenario_id!r}; known: {known}")
    meta = tomllib.loads((root / "scenario.toml").read_text())
    unknown = set(meta) - KEYS
    if unknown:
        raise ValueError(f"{scenario_id}/scenario.toml: unknown keys {sorted(unknown)}")
    if meta.get("category") not in CATEGORIES:
        raise ValueError(f"{scenario_id}: category must be one of {CATEGORIES}")
    setup = meta.get("setup", {})
    if (
        not isinstance(setup, dict)
        or set(setup) - {"npm", "go"}
        or not all(isinstance(v, bool) for v in setup.values())
    ):
        raise ValueError(f"{scenario_id}: [setup] accepts only boolean npm and go")
    if setup.get("npm") and not all((root / "seed" / name).is_file() for name in ("package.json", "package-lock.json")):
        raise ValueError(f"{scenario_id}: npm setup needs both pinned seed manifests")
    run = meta.get("run", {})
    unknown = set(run) - RUN_KEYS
    if unknown:
        raise ValueError(f"{scenario_id}/scenario.toml: unknown [run] keys {sorted(unknown)}")
    if run.get("expected", "complete") not in EXPECTED:
        raise ValueError(f"{scenario_id}: [run] expected must be one of {EXPECTED}")
    fake = meta.get("fake", {})
    unknown = set(fake) - FAKE_KEYS
    if unknown:
        raise ValueError(f"{scenario_id}/scenario.toml: unknown [fake] keys {sorted(unknown)}")
    hybrid = meta.get("hybrid", {})
    unknown = set(hybrid) - HYBRID_KEYS
    if unknown:
        raise ValueError(f"{scenario_id}/scenario.toml: unknown [hybrid] keys {sorted(unknown)}")
    stages = [hybrid.get(key, []) for key in sorted(HYBRID_KEYS)]
    if hybrid and (
        not all(isinstance(row, list) and all(isinstance(s, str) and s for s in row) for row in stages)
        or not any(stages)
        or set(stages[0]) & set(stages[1])
    ):
        raise ValueError(
            f"{scenario_id}: [hybrid] scripted and first_attempt are lists of stage names, together "
            "not empty, with no stage in both"
        )
    answers = fake.get("answers", {})
    criteria = fake.get("criteria", {})
    if not isinstance(criteria, dict) or not all(
        isinstance(key, str) and isinstance(value, str) and value.strip() for key, value in criteria.items()
    ):
        raise ValueError(f"{scenario_id}: [fake] criteria maps ids to nonempty criterion definitions")
    supersedes = fake.get("supersedes", {})
    if not isinstance(supersedes, dict) or not all(
        key in criteria
        and isinstance(rows, list)
        and rows
        and all(isinstance(row, dict) and set(row) == {"file", "test"} for row in rows)
        for key, rows in supersedes.items()
    ):
        raise ValueError(f"{scenario_id}: [fake] supersedes maps [fake] criteria ids to lists of {{file, test}}")
    if not isinstance(answers, dict) or not all(isinstance(value, str) and value.strip() for value in answers.values()):
        raise ValueError(f"{scenario_id}: [fake] answers maps question ids to nonempty answers")
    review_limit = fake.get("plan_review_call_limit")
    if review_limit is not None and (type(review_limit) is not int or review_limit < 2):
        raise ValueError(f"{scenario_id}: [fake] plan_review_call_limit must be a finite integer of at least 2")
    acknowledge = _acknowledge(scenario_id, meta, fake)
    turns = []
    for number, turn in enumerate(meta.get("turn", []), start=1):
        if (
            not isinstance(turn, dict)
            or set(turn) - TURN_KEYS
            or not {"after", "say"} <= set(turn)
            or not isinstance(turn["say"], str)
            or not turn["say"].strip()
        ):
            raise ValueError(
                f"{scenario_id}: [[turn]] {number} needs exactly `after` and a nonempty `say` "
                "(plus optional `report` and `if_different`)"
            )
        if turn["after"] not in TURN_AFTER:
            raise ValueError(
                f'{scenario_id}: [[turn]] {number} after must be "complete": a follow-up '
                "continues only a finished run (docs/cli.md)"
            )
        if "report" in turn:
            report = turn["report"]
            if (
                not isinstance(report, str)
                or not report.strip()
                or report != report.strip()
                or report.startswith("/")
                or "\\" in report
                or ".." in report.split("/")
            ):
                raise ValueError(f"{scenario_id}: [[turn]] {number} report must be a relative workspace path")
        else:
            report = ""
        report_kind = turn.get("report_kind", "")
        if_different = turn.get("if_different")
        if if_different is not None:
            if (
                not report
                or report_kind
                or not isinstance(if_different, dict)
                or set(if_different) != IF_DIFFERENT_KEYS
                or not all(isinstance(if_different[k], str) and if_different[k].strip() for k in IF_DIFFERENT_KEYS)
                or if_different["replace"] not in turn["say"]
            ):
                raise ValueError(
                    f"{scenario_id}: [[turn]] {number} if_different needs `report` (without `report_kind`) and "
                    f"nonempty {sorted(IF_DIFFERENT_KEYS)} with `replace` present in `say`"
                )
            try:
                for _, field_name, format_spec, conversion in string.Formatter().parse(if_different["with"]):
                    if field_name is not None and (
                        field_name not in IF_DIFFERENT_FIELDS or format_spec or conversion is not None
                    ):
                        raise ValueError("unsupported placeholder")
            except ValueError:
                raise ValueError(
                    f"{scenario_id}: [[turn]] {number} if_different.with may only use "
                    "{report} and {actual} placeholders"
                ) from None
            if_different = dict(if_different)
        elif report:
            if report_kind not in REPORT_KINDS:
                raise ValueError(
                    f"{scenario_id}: [[turn]] {number} report without if_different needs report_kind in {REPORT_KINDS}"
                )
        elif report_kind:
            raise ValueError(f"{scenario_id}: [[turn]] {number} report_kind requires `report`")
        turns.append(Turn(turn["after"], turn["say"].strip(), report, report_kind, if_different))
    turn_paths = fake.get("turn_paths", [])
    if turn_paths and (
        len(turn_paths) != len(turns) + 1
        or not all(
            isinstance(row, list)
            and row
            and all(isinstance(p, str) and p and not p.startswith("/") and ".." not in p.split("/") for p in row)
            for row in turn_paths
        )
    ):
        raise ValueError(
            f"{scenario_id}: [fake] turn_paths needs one list of relative path prefixes per turn, "
            f"the brief included ({len(turns) + 1})"
        )
    # The scripted model tells turns apart by the message the handoff's task starts with (it serves
    # turn_paths and per-turn reports by it), so a message may not begin another (an identical one
    # does) or the brief, which is turn 0's task.
    brief_from = meta.get("brief_from")
    if "brief" in meta and "brief_from" in meta:
        raise ValueError(f"{scenario_id}: brief and brief_from cannot both be specified")
    if brief_from is not None and (
        not isinstance(brief_from, str)
        or not brief_from
        or Path(brief_from).name != brief_from
        or brief_from == scenario_id
    ):
        raise ValueError(f"{scenario_id}: brief_from must name a different catalog scenario")
    brief = (
        meta["brief"]
        if "brief" in meta
        else ((CATALOG / brief_from / "brief.md") if brief_from else root / "brief.md").read_text()
    )
    if not isinstance(brief, str) or not brief.strip():
        raise ValueError(f"{scenario_id}: brief must be nonempty text")
    brief = brief.strip()
    components = meta.get("components", {})
    if not isinstance(components, dict) or (
        components and (meta["category"] != "components" or set(components) != {"architecture"})
    ):
        raise ValueError(f"{scenario_id}: [components] needs category components and only architecture")
    architecture = components.get("architecture", "")
    if meta["category"] == "components" and (
        not isinstance(architecture, str)
        or not architecture
        or Path(architecture).name != architecture
        or architecture == scenario_id
        or not (CATALOG / architecture / "scenario.toml").is_file()
    ):
        raise ValueError(f"{scenario_id}: components architecture must name a different existing catalog scenario")
    says = [turn.say for turn in turns]
    if any(i != j and says[j].startswith(says[i]) for i in range(len(says)) for j in range(len(says))) or any(
        brief.startswith(say) for say in says
    ):
        raise ValueError(f"{scenario_id}: no turn's message may begin another's or the brief")
    parsed_person = person_answers.parse(scenario_id, meta.get("person"))
    max_turn = len(turns) + 1
    if any(t > max_turn for entry in parsed_person for t in entry.get("turns") or ()):
        raise ValueError(f"{scenario_id}: [person] answers turns cannot exceed the scenario's {max_turn} turn(s)")
    conformance = _conformance(scenario_id, meta)
    pinned = None
    if "seed" in meta:
        pinned = pinned_seed.parse(scenario_id, meta["seed"])
        if (root / "seed").exists():
            raise ValueError(f"{scenario_id}: a [seed] repository and a seed/ directory cannot both be specified")
        if setup.get("npm"):
            raise ValueError(f"{scenario_id}: [setup] npm needs a seed/ directory's pinned manifests, not a [seed]")
    if setup.get("go") and not pinned:
        raise ValueError(f"{scenario_id}: Go setup needs a pinned [seed]")
    return Scenario(
        id=scenario_id,
        dir=root,
        title=meta["title"],
        category=meta["category"],
        brief=brief,
        requires=tuple(meta.get("requires", ())),
        fake_check=meta.get("fake", {}).get("check"),
        max_steps=run.get("max_steps", 40),
        timeout_minutes=run.get("timeout_minutes", 60),
        expected=run.get("expected", "complete"),
        known_failure=run.get("known_failure", ""),
        fake_flags=tuple(fake.get("flags", ())),
        fake_fault=fake.get("fault", ""),
        fake_live_calls=bool(fake.get("live_investigator", False)),
        fake_probe=fake.get("probe", ""),
        fake_plan_review_call_limit=review_limit,
        turns=tuple(turns),
        requires_stages=tuple(run.get("requires_stages", ())),
        fake_milestones=tuple(fake.get("milestones", ())),
        fake_criteria=dict(criteria),
        fake_supersedes=dict(supersedes),
        fake_turn_paths=tuple(tuple(row) for row in turn_paths),
        fake_answers=tuple(sorted(answers.items())),
        fake_acknowledge=acknowledge,
        person_answers=parsed_person,
        person_spec=_person_spec(scenario_id, meta.get("person")),
        hybrid_scripted=tuple(hybrid.get("scripted", ())),
        hybrid_first_attempt=tuple(hybrid.get("first_attempt", ())),
        components_architecture=architecture,
        conformance=conformance,
        npm_setup=setup.get("npm", False),
        go_setup=setup.get("go", False),
        seed_source=pinned,
    )


def _person_spec(scenario_id: str, table: object) -> str:
    spec = table.get("spec", "") if isinstance(table, dict) else ""
    if not isinstance(spec, str) or ("spec" in (table or {}) and not spec.strip()):
        raise ValueError(f"{scenario_id}: [person] spec is nonempty text")
    return spec.strip()


def _acknowledge(scenario_id: str, meta: dict, fake: dict) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """The validated [fake] acknowledge table, as sorted (pause status, flags) pairs.

    Each key is a PAUSED_* status; each value the nonempty list of flags the person types with
    --resume-paused (the driver adds that flag itself, so it may not be listed)."""
    table = fake.get("acknowledge", {})
    if not isinstance(table, dict) or not all(
        isinstance(pause, str)
        and pause.startswith("PAUSED_")
        and isinstance(flags, list)
        and flags
        and all(isinstance(flag, str) and flag.strip() for flag in flags)
        and "--resume-paused" not in flags
        for pause, flags in table.items()
    ):
        raise ValueError(
            f"{scenario_id}: [fake] acknowledge maps a PAUSED_* status to the nonempty list of flags "
            'a person types with --resume-paused, such as { PAUSED_COST_LIMIT = ["--max-cost-usd", "100"] }'
        )
    if table and meta["category"] in ACKNOWLEDGE_UNSERVED:
        raise ValueError(f"{scenario_id}: [fake] acknowledge is served only to a single run, not a {meta['category']}")
    return tuple(sorted((pause, tuple(flags)) for pause, flags in table.items()))


def _conformance(scenario_id: str, meta: dict) -> dict:
    """The validated [conformance] table ({} for any other category)."""
    table = meta.get("conformance", {})
    if meta["category"] != "conformance":
        if table:
            raise ValueError(f'{scenario_id}: a [conformance] table needs category = "conformance"')
        return {}
    if not isinstance(table, dict) or set(table) - set(CONFORMANCE_MOMENTS):
        raise ValueError(f"{scenario_id}: [conformance] accepts only {sorted(CONFORMANCE_MOMENTS)}")
    for name, row in table.items():
        required = CONFORMANCE_MOMENTS[name] - {"after_failed"}
        if (
            not isinstance(row, dict)
            or set(row) - CONFORMANCE_MOMENTS[name]
            or not all(isinstance(row.get(key), str) and row[key].strip() for key in required)
            or type(row.get("after_failed", False)) is not bool
        ):
            raise ValueError(f"{scenario_id}: [conformance] {name} needs nonempty {sorted(required)}")
    return table


def load_all() -> list[Scenario]:
    return [load(path.name) for path in _dirs()]


def _dirs() -> list[Path]:
    return sorted(path for path in CATALOG.iterdir() if (path / "scenario.toml").is_file())
