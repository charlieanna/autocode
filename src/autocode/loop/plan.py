"""Single canonical plan model, exact SHA-256 approval tokens, and requirements handoff.

Replaces legacy split ``required_behaviors`` / ``technical_approach`` plan prose with one
canonical ``CanonicalPlan`` whose SHA-256 approval token (``rN:<sha256>``) locks the exact
approved scope, milestones, ``guard:`` criteria, and ``supersedes`` declarations.

Zero legacy ``tools/`` imports and zero ``except ImportError:`` shims.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from autocode.proof.judgment import GuardCriterion, SupersededTest

MAX_PLAN_REVIEW_CALLS = 2

ConcernSeverity = Literal["blocking", "advisory"]


class PlanError(ValueError):
    """Raised when a plan or requirements handoff is invalid."""


class StaleTokenError(PlanError):
    """Raised when a submitted plan approval token does not match the current plan revision."""


@dataclass(frozen=True, slots=True)
class GuardSpec:
    """Pass-to-pass guard declared in a canonical plan (named test or shell command)."""

    criterion_id: str
    test_name: str | None = None
    command: str | None = None

    def to_criterion(self) -> GuardCriterion:
        return GuardCriterion(criterion_id=self.criterion_id, test_name=self.test_name, command=self.command)


@dataclass(frozen=True, slots=True)
class SupersedesSpec:
    """Approved original-test replacement declared in a canonical plan."""

    criterion_id: str
    file: str
    test: str
    reason: str = ""

    def to_superseded_test(self) -> SupersededTest:
        return SupersededTest(file=self.file, test=self.test, criterion_id=self.criterion_id)


@dataclass(frozen=True, slots=True)
class PlanMilestone:
    """One sequential build milestone (``advisory_paths`` is strictly advisory, never hard-reverted)."""

    id: str
    title: str
    description: str
    acceptance_criteria: tuple[str, ...] = ()
    advisory_paths: tuple[str, ...] = ()
    guard_only: bool = False


@dataclass(frozen=True, slots=True)
class ReviewConcern:
    """One concrete Plan Reviewer concern surfaced to Architect or human at the 2-call cap."""

    id: str
    severity: ConcernSeverity
    summary: str
    file_ref: str = ""
    requested_change: str = ""


@dataclass(frozen=True, slots=True)
class PlanReviewVerdict:
    """Structured output of one bounded second-vendor Plan Reviewer call (round 1 or 2)."""

    round_number: int
    approved: bool
    summary: str
    concerns: tuple[ReviewConcern, ...] = ()
    reviewer_backend: str = ""
    reviewer_model: str = ""

    def blocking_concerns(self) -> tuple[ReviewConcern, ...]:
        return tuple(c for c in self.concerns if c.severity == "blocking")


@dataclass(frozen=True, slots=True)
class RequirementsHandoff:
    """Validated outer-agent ``--requirements-file`` packet skipping redundant intake questions."""

    intended_outcome: str
    required_behaviors: tuple[str, ...] = ()
    acceptance_tests: tuple[str, ...] = ()
    constraints: tuple[str, ...] = ()
    exclusions: tuple[str, ...] = ()
    provenance: str = "outer_agent"


@dataclass(frozen=True, slots=True)
class CanonicalPlan:
    """The single canonical plan produced by ``Architect`` and locked by exact-token approval."""

    revision: int
    summary: str
    milestones: tuple[PlanMilestone, ...]
    guards: tuple[GuardSpec, ...] = ()
    supersedes: tuple[SupersedesSpec, ...] = ()
    assumptions: tuple[str, ...] = ()
    constraints: tuple[str, ...] = ()
    exclusions: tuple[str, ...] = ()
    guard_only: bool = False
    allow_import_seam: bool = True

    def validate(self) -> None:
        if self.revision < 1:
            raise PlanError(f"plan revision must be >= 1, got {self.revision}")
        if not self.summary.strip():
            raise PlanError("plan summary must be non-empty")
        if not self.milestones:
            raise PlanError("plan must declare at least one milestone")
        seen_ids: set[str] = set()
        for ms in self.milestones:
            if not ms.id.strip() or not ms.title.strip():
                raise PlanError(f"milestone requires non-empty id and title: {ms!r}")
            if ms.id in seen_ids:
                raise PlanError(f"duplicate milestone id: {ms.id!r}")
            seen_ids.add(ms.id)
        for milestone in self.milestones:
            if any(criterion.strip() == "check: run" for criterion in milestone.acceptance_criteria):
                raise PlanError("check: run requires a command")
        for guard in self.guards:
            has_test = bool(guard.test_name and guard.test_name.strip())
            has_cmd = bool(guard.command and guard.command.strip())
            if not has_test and not has_cmd:
                raise PlanError(f"guard {guard.criterion_id!r} must specify test_name or command")
            if has_test and has_cmd:
                raise PlanError(f"guard {guard.criterion_id!r} must specify either test_name or command, not both")
        for sup in self.supersedes:
            if not sup.file.strip() or not sup.test.strip():
                raise PlanError(f"supersedes {sup.criterion_id!r} must specify non-empty file and test")

    def to_dict(self) -> dict[str, Any]:
        return json.loads(json.dumps(asdict(self)))

    def canonical_bytes(self) -> bytes:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":")).encode()

    def approval_token(self) -> str:
        """Exact SHA-256 lock token ``r{revision}:{sha256}`` for human approval."""
        digest = hashlib.sha256(self.canonical_bytes()).hexdigest()
        return f"r{self.revision}:{digest}"

    def acceptance_commands(self) -> tuple[str, ...]:
        prefix = "check: run "
        return tuple(
            dict.fromkeys(
                criterion.removeprefix(prefix).strip()
                for milestone in self.milestones
                for criterion in milestone.acceptance_criteria
                if criterion.startswith(prefix)
            )
        )

    def proof_guards(self) -> tuple[GuardCriterion, ...]:
        return tuple(g.to_criterion() for g in self.guards)

    def proof_supersedes(self) -> tuple[SupersededTest, ...]:
        return tuple(s.to_superseded_test() for s in self.supersedes)


def plan_from_dict(data: Mapping[str, Any]) -> CanonicalPlan:
    """Deserialize and validate a ``CanonicalPlan`` from a JSON mapping."""
    if not isinstance(data, Mapping):
        raise PlanError("plan payload must be a JSON object")
    raw_milestones = data.get("milestones")
    if not isinstance(raw_milestones, (list, tuple)) or not raw_milestones:
        raise PlanError("plan requires a non-empty 'milestones' list")
    milestones: list[PlanMilestone] = []
    for item in raw_milestones:
        if not isinstance(item, Mapping):
            raise PlanError("each milestone must be a JSON object")
        milestones.append(
            PlanMilestone(
                id=str(item.get("id") or "").strip(),
                title=str(item.get("title") or "").strip(),
                description=str(item.get("description") or "").strip(),
                acceptance_criteria=tuple(
                    str(x).strip() for x in (item.get("acceptance_criteria") or ()) if str(x).strip()
                ),
                advisory_paths=tuple(str(x).strip() for x in (item.get("advisory_paths") or ()) if str(x).strip()),
                guard_only=bool(item.get("guard_only", False)),
            )
        )
    guards = tuple(
        GuardSpec(
            criterion_id=str(g.get("criterion_id") or "").strip(),
            test_name=str(g["test_name"]).strip() if g.get("test_name") else None,
            command=str(g["command"]).strip() if g.get("command") else None,
        )
        for g in (data.get("guards") or ())
        if isinstance(g, Mapping)
    )
    supersedes = tuple(
        SupersedesSpec(
            criterion_id=str(s.get("criterion_id") or "").strip(),
            file=str(s.get("file") or "").strip(),
            test=str(s.get("test") or "").strip(),
            reason=str(s.get("reason") or "").strip(),
        )
        for s in (data.get("supersedes") or ())
        if isinstance(s, Mapping)
    )
    plan = CanonicalPlan(
        revision=int(data.get("revision") or 1),
        summary=str(data.get("summary") or "").strip(),
        milestones=tuple(milestones),
        guards=guards,
        supersedes=supersedes,
        assumptions=tuple(str(x).strip() for x in (data.get("assumptions") or ()) if str(x).strip()),
        constraints=tuple(str(x).strip() for x in (data.get("constraints") or ()) if str(x).strip()),
        exclusions=tuple(str(x).strip() for x in (data.get("exclusions") or ()) if str(x).strip()),
        guard_only=bool(data.get("guard_only", False)),
        allow_import_seam=bool(data.get("allow_import_seam", True)),
    )
    plan.validate()
    return plan


def verify_approval_token(plan: CanonicalPlan, submitted_token: str) -> str:
    """Verify ``submitted_token`` against ``plan.approval_token()`` using constant-time comparison."""
    expected = plan.approval_token()
    candidate = (submitted_token or "").strip()
    if not candidate or not hmac.compare_digest(expected, candidate):
        raise StaleTokenError(
            f"stale or invalid plan approval token for revision r{plan.revision} "
            "(submitted token does not match current canonical plan digest)"
        )
    return expected


def load_requirements_handoff(path: Path) -> RequirementsHandoff:
    """Read and validate an outer-agent ``--requirements-file`` JSON packet."""
    raw_text = Path(path).expanduser().resolve().read_text(encoding="utf-8")
    try:
        parsed = json.loads(raw_text)
    except ValueError as error:
        raise PlanError(f"requirements file must be valid UTF-8 JSON: {error}") from None
    if not isinstance(parsed, dict):
        raise PlanError("requirements file must contain a JSON object")
    body = parsed["requirements"] if isinstance(parsed.get("requirements"), dict) else parsed
    outcome = body.get("intended_outcome")
    if not isinstance(outcome, str) or not outcome.strip():
        raise PlanError("requirements file requires a non-empty string 'intended_outcome'")

    def _str_tuple(raw: Any, field_name: str) -> tuple[str, ...]:
        if raw is None:
            return ()
        if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
            raise PlanError(f"requirements file field {field_name!r} must be a list of strings")
        return tuple(item.strip() for item in raw if item.strip())

    raw_tests = body.get("acceptance_tests") if "acceptance_tests" in body else body.get("acceptance_examples")
    raw_excl = body.get("exclusions") if "exclusions" in body else body.get("scope_exclusions")
    return RequirementsHandoff(
        intended_outcome=outcome.strip(),
        required_behaviors=_str_tuple(body.get("required_behaviors"), "required_behaviors"),
        acceptance_tests=_str_tuple(raw_tests, "acceptance_tests"),
        constraints=_str_tuple(body.get("constraints"), "constraints"),
        exclusions=_str_tuple(raw_excl, "exclusions"),
    )


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def save_plan(run_dir: Path, plan: CanonicalPlan, *, approved: bool = False) -> Path:
    """Atomically save ``plan`` under ``run_dir/plans/r{revision}.json`` (and ``approved.json`` if approved)."""
    plan.validate()
    plans_dir = Path(run_dir).resolve() / "plans"
    rev_path = plans_dir / f"r{plan.revision}.json"
    payload: dict[str, Any] = {
        "approval_token": plan.approval_token(),
        "plan": plan.to_dict(),
    }
    _atomic_write_json(rev_path, payload)
    if approved:
        _atomic_write_json(plans_dir / "approved.json", payload)
    return rev_path


def save_requirements_handoff(run_dir: Path, handoff: RequirementsHandoff) -> Path:
    """Persist validated ``RequirementsHandoff`` inside ``run_dir`` for crash-safe planning recovery."""
    path = Path(run_dir).resolve() / "requirements.json"
    _atomic_write_json(path, asdict(handoff))
    return path


def load_saved_requirements(run_dir: Path) -> RequirementsHandoff | None:
    """Reload a previously persisted ``RequirementsHandoff`` if present."""
    path = Path(run_dir).resolve() / "requirements.json"
    if not path.is_file():
        return None
    try:
        return load_requirements_handoff(path)
    except (OSError, ValueError, PlanError):
        return None


def load_plan(
    run_dir: Path,
    *,
    revision: int | None = None,
    approved: bool = False,
    expected_token: str | None = None,
) -> CanonicalPlan:
    """Load a saved ``CanonicalPlan`` and verify mandatory envelope & expected approval tokens."""
    plans_dir = Path(run_dir).resolve() / "plans"
    if approved:
        target = plans_dir / "approved.json"
    elif revision is not None:
        target = plans_dir / f"r{revision}.json"
    else:
        candidates = sorted(
            (p for p in plans_dir.glob("r*.json") if p.stem[1:].isdigit()),
            key=lambda p: int(p.stem[1:]),
        )
        if not candidates:
            raise PlanError(f"no saved plan revisions found under {plans_dir}")
        target = candidates[-1]
    if not target.is_file():
        raise PlanError(f"saved plan file not found: {target}")
    raw = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping) or not isinstance(raw.get("plan"), Mapping):
        raise PlanError(f"invalid saved plan envelope: {target}")
    plan = plan_from_dict(raw["plan"])
    stored_token = str(raw.get("approval_token") or "").strip()
    if not stored_token:
        raise PlanError(f"saved plan file missing required approval_token: {target}")
    actual_token = plan.approval_token()
    if not hmac.compare_digest(actual_token, stored_token):
        raise PlanError(f"saved plan file tampered (token mismatch): {target}")
    if expected_token is not None and not hmac.compare_digest(actual_token, expected_token.strip()):
        raise PlanError(
            f"saved plan token mismatch against recorded approval (expected {expected_token!r}, got {actual_token!r})"
        )
    return plan


def serialize_concerns(concerns: Sequence[ReviewConcern]) -> list[dict[str, str]]:
    return [asdict(c) for c in concerns]


def deserialize_concerns(raw: Sequence[Mapping[str, Any]]) -> tuple[ReviewConcern, ...]:
    out: list[ReviewConcern] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        sev_raw = str(item.get("severity") or "blocking").strip().lower()
        sev: ConcernSeverity = "advisory" if sev_raw == "advisory" else "blocking"
        out.append(
            ReviewConcern(
                id=str(item.get("id") or "").strip(),
                severity=sev,
                summary=str(item.get("summary") or "").strip(),
                file_ref=str(item.get("file_ref") or "").strip(),
                requested_change=str(item.get("requested_change") or "").strip(),
            )
        )
    return tuple(out)
