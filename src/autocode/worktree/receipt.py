"""Source-tree-pinned, scannable verified PR receipts for ``run`` and ``verify --plan``.

Refuses to emit a verified PR receipt if:
- The workspace's live ``source_tree_sha256`` drifted from the verified snapshot.
- Deterministic proof status is not ``PASS`` or ``DOCS_ONLY``.
- Second-vendor read-only Verifier did not approve.
- Any surviving mutant or uncovered hunk gap lacks a matching source-pinned waiver.

Zero legacy ``tools/`` imports and zero ``except ImportError:`` shims.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from autocode.proof.judgment import ProofVerdict

from .tree_sha import SnapshotKind, WorktreeError, snapshot_source_tree

ReceiptMode = Literal["run", "verify_plan"]
VerifiedProofStatus = Literal["PASS", "DOCS_ONLY"]
VerifiedDiffKind = Literal["code", "docs_only", "mixed"]

_PLAN_TOKEN_RE = re.compile(r"^r[1-9]\d*:[0-9a-f]{64}$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_MAX_RECEIPT_TEST_IDS = 100
_MAX_RECEIPT_TEST_ID_CHARS = 240


def _bound_receipt_ids(items: Sequence[str]) -> tuple[str, ...]:
    out: list[str] = []
    for item in items[:_MAX_RECEIPT_TEST_IDS]:
        if len(item) > _MAX_RECEIPT_TEST_ID_CHARS:
            out.append(item[: _MAX_RECEIPT_TEST_ID_CHARS - 3] + "...")
        else:
            out.append(item)
    return tuple(out)


class ReceiptError(WorktreeError):
    """Raised when verification prerequisites for a PR receipt are not satisfied."""


@dataclass(frozen=True, slots=True)
class GapWaiver:
    """One source-pinned gap waiver recorded by the read-only second-vendor Verifier."""

    gap_id: str
    blob_sha256: str
    reason: str


@dataclass(frozen=True, slots=True)
class PRReceipt:
    """Structured, cryptographically pinned verification receipt for a PR."""

    schema_version: int
    mode: ReceiptMode
    run_id: str
    plan_token: str
    base_commit: str
    head_commit: str
    branch_name: str
    source_tree_sha256: str
    proof_status: VerifiedProofStatus
    diff_kind: VerifiedDiffKind
    fail_to_pass: tuple[str, ...]
    pass_to_pass: tuple[str, ...]
    superseded_matched: tuple[str, ...]
    mutants_killed: int
    mutants_survived: int
    verifier_backend: str
    verifier_model: str
    verifier_approved: bool
    waived_gap_ids: tuple[str, ...]
    changed_files: tuple[str, ...]
    usage_by_role: Mapping[str, Mapping[str, int | float | None]]
    waived_gaps: tuple[GapWaiver, ...] = ()
    verified_workspace: str = ""
    snapshot_kind: SnapshotKind = "working_tree"
    fail_to_pass_count: int = 0
    pass_to_pass_count: int = 0
    superseded_matched_count: int = 0

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def validate_gap_waivers(
    workspace: Path,
    proof_verdict: ProofVerdict,
    waivers: Sequence[GapWaiver],
) -> tuple[tuple[GapWaiver, ...], tuple[str, ...]]:
    """Validate source-pinned gap waivers against ``proof_verdict`` and live pinned workspace bytes.

    Enforces:
    - Unique, known ``gap_id`` values (duplicate or unknown IDs fail closed).
    - Non-empty rationale.
    - Valid 64-hex SHA-256 on BOTH the proof gap and the waiver.
    - Exact equality with BOTH ``gap.blob_sha256`` AND the live workspace blob SHA-256.
    """
    snap = snapshot_source_tree(workspace)
    gaps_by_id = {gap.gap_id: gap for gap in proof_verdict.gap_map.gaps}
    waiver_by_id: dict[str, GapWaiver] = {}
    problems: list[str] = []

    for w in waivers:
        gid = w.gap_id.strip()
        if not gid:
            problems.append("waiver missing gap_id")
            continue
        if gid in waiver_by_id:
            problems.append(f"duplicate gap waiver for {gid!r}")
            continue
        if gid not in gaps_by_id:
            problems.append(f"unknown gap waiver {gid!r}")
            continue
        if not w.reason.strip():
            problems.append(f"gap waiver for {gid!r} requires a non-empty reason")
            continue
        waiver_sha = w.blob_sha256.strip().lower()
        if not _SHA256_HEX_RE.fullmatch(waiver_sha):
            problems.append(f"gap waiver for {gid!r} has invalid blob_sha256 {w.blob_sha256!r}")
            continue
        waiver_by_id[gid] = GapWaiver(gap_id=gid, blob_sha256=waiver_sha, reason=w.reason.strip())

    validated: list[GapWaiver] = []
    for gap in proof_verdict.gap_map.gaps:
        gap_sha = gap.blob_sha256.strip().lower()
        if not _SHA256_HEX_RE.fullmatch(gap_sha):
            problems.append(f"{gap.gap_id} ({gap.path}:{gap.line} missing valid proof blob_sha256)")
            continue
        live_entry = snap.entries.get(gap.path)
        if live_entry is None or live_entry.sha256 != gap_sha:
            problems.append(f"{gap.gap_id} ({gap.path}:{gap.line} live workspace blob drifted from proof hash)")
            continue
        waiver = waiver_by_id.get(gap.gap_id)
        if waiver is None or waiver.blob_sha256 != gap_sha:
            problems.append(f"{gap.gap_id} ({gap.path}:{gap.line} {gap.detail})")
            continue
        validated.append(waiver)
    return tuple(validated), tuple(problems)


def build_pr_receipt(
    *,
    workspace: Path,
    mode: ReceiptMode,
    run_id: str,
    plan_token: str,
    base_commit: str,
    head_commit: str,
    branch_name: str,
    source_tree_sha256: str,
    proof_verdict: ProofVerdict,
    verifier_backend: str,
    verifier_model: str,
    verifier_approved: bool,
    changed_files: Sequence[str],
    waivers: Sequence[GapWaiver] = (),
    usage_by_role: Mapping[str, Mapping[str, int | float | None]] | None = None,
    recorded_workspace: Path | None = None,
    snapshot_kind: SnapshotKind = "working_tree",
) -> PRReceipt:
    """Validate every verification invariant and build a source-tree-pinned ``PRReceipt``."""
    if not run_id.strip():
        raise ReceiptError("PR receipt requires a non-empty run_id")
    if not _PLAN_TOKEN_RE.fullmatch(plan_token.strip()):
        raise ReceiptError(f"PR receipt requires a SHA-256 plan approval token (rN:<sha256>), got {plan_token!r}")
    if not verifier_approved:
        raise ReceiptError("PR receipt refused: second-vendor Verifier has not approved this change")
    if not verifier_backend.strip() or not verifier_model.strip():
        raise ReceiptError("PR receipt requires non-empty verifier_backend and verifier_model")
    if proof_verdict.status not in ("PASS", "DOCS_ONLY"):
        raise ReceiptError(f"PR receipt refused: proof status is {proof_verdict.status!r} (must be PASS or DOCS_ONLY)")
    if proof_verdict.diff_kind == "empty":
        raise ReceiptError("PR receipt refused: diff_kind is 'empty'")

    # Verify live workspace matches the exact pinned source_tree_sha256!
    snap = snapshot_source_tree(workspace)
    if snap.sha256 != source_tree_sha256.strip().lower():
        raise ReceiptError(
            f"PR receipt refused: workspace drifted since verification (expected source_tree_sha256={source_tree_sha256})"
        )

    # Every surviving mutant / uncovered hunk gap must have a unique, source-pinned waiver matching live bytes.
    validated_waivers, unresolved = validate_gap_waivers(workspace, proof_verdict, waivers)
    if unresolved:
        raise ReceiptError(f"PR receipt refused: unresolved proof gap(s) or invalid waiver(s): {list(unresolved)}")

    proof_status: VerifiedProofStatus = "DOCS_ONLY" if proof_verdict.status == "DOCS_ONLY" else "PASS"
    diff_kind: VerifiedDiffKind = (
        "docs_only"
        if proof_verdict.diff_kind == "docs_only"
        else ("mixed" if proof_verdict.diff_kind == "mixed" else "code")
    )

    return PRReceipt(
        schema_version=1,
        mode=mode,
        run_id=run_id.strip(),
        plan_token=plan_token.strip(),
        base_commit=base_commit.strip(),
        head_commit=head_commit.strip(),
        branch_name=branch_name.strip(),
        source_tree_sha256=source_tree_sha256.strip().lower(),
        proof_status=proof_status,
        diff_kind=diff_kind,
        fail_to_pass=_bound_receipt_ids(proof_verdict.fail_to_pass),
        pass_to_pass=_bound_receipt_ids(proof_verdict.pass_to_pass),
        superseded_matched=_bound_receipt_ids(proof_verdict.superseded_matched),
        mutants_killed=proof_verdict.gap_map.killed_count,
        mutants_survived=proof_verdict.gap_map.survived_count,
        verifier_backend=verifier_backend.strip(),
        verifier_model=verifier_model.strip(),
        verifier_approved=True,
        waived_gap_ids=tuple(w.gap_id for w in validated_waivers),
        changed_files=tuple(sorted(set(changed_files))),
        usage_by_role={role: dict(stats) for role, stats in (usage_by_role or {}).items()},
        waived_gaps=validated_waivers,
        verified_workspace=str(Path(recorded_workspace if recorded_workspace is not None else workspace).resolve()),
        snapshot_kind=snapshot_kind,
        fail_to_pass_count=len(proof_verdict.fail_to_pass),
        pass_to_pass_count=len(proof_verdict.pass_to_pass),
        superseded_matched_count=len(proof_verdict.superseded_matched),
    )


def render_pr_markdown(receipt: PRReceipt, *, title: str = "", summary: str = "") -> str:
    """Render a compact, scannable Markdown PR body pinned to ``receipt.source_tree_sha256``."""
    lines: list[str] = []
    if title.strip():
        lines.append(f"## {title.strip()}")
        lines.append("")
    if summary.strip():
        lines.append(summary.strip())
        lines.append("")

    lines.extend(
        [
            "### Verification Receipt",
            "",
            "| Field | Value |",
            "| --- | --- |",
            f"| Mode | `{receipt.mode}` |",
            f"| Run ID | `{receipt.run_id}` |",
            f"| Plan Token | `{receipt.plan_token}` |",
            f"| Base Commit | `{receipt.base_commit[:12]}` |",
            f"| Branch | `{receipt.branch_name}` |",
            f"| Source Tree SHA-256 | `{receipt.source_tree_sha256}` |",
            f"| Deterministic Proof | `{receipt.proof_status}` (`{receipt.diff_kind}`) |",
            f"| Mutants | `{receipt.mutants_killed}` killed, `{receipt.mutants_survived}` survived (`{len(receipt.waived_gap_ids)}` waived) |",
            f"| Independent Verifier | `{receipt.verifier_backend}/{receipt.verifier_model}` (`APPROVED`) |",
            "",
        ]
    )

    if receipt.fail_to_pass:
        f2p_total = max(receipt.fail_to_pass_count, len(receipt.fail_to_pass))
        lines.append(f"### Fail-to-Pass Proving Tests ({f2p_total})")
        lines.extend(f"- `{tid}`" for tid in receipt.fail_to_pass[:25])
        if f2p_total > 25:
            lines.append(f"- ... ({f2p_total - 25} more)")
        lines.append("")
    if receipt.pass_to_pass:
        p2p_total = max(receipt.pass_to_pass_count, len(receipt.pass_to_pass))
        lines.append(f"### Guard / Pass-to-Pass Tests ({p2p_total})")
        lines.extend(f"- `{tid}`" for tid in receipt.pass_to_pass[:25])
        if p2p_total > 25:
            lines.append(f"- ... ({p2p_total - 25} more)")
        lines.append("")
    if receipt.superseded_matched:
        sup_total = max(receipt.superseded_matched_count, len(receipt.superseded_matched))
        lines.append(f"### Approved Superseded Tests ({sup_total})")
        lines.extend(f"- `{tid}`" for tid in receipt.superseded_matched[:25])
        if sup_total > 25:
            lines.append(f"- ... ({sup_total - 25} more)")
        lines.append("")
    if receipt.changed_files:
        lines.append(f"### Changed Files ({len(receipt.changed_files)})")
        lines.extend(f"- `{path}`" for path in receipt.changed_files[:40])
        lines.append("")
    if receipt.usage_by_role:
        lines.extend(
            [
                "### Multi-Vendor Usage",
                "",
                "| Role | Input Tokens | Output Tokens | Cached Tokens |",
                "| --- | ---: | ---: | ---: |",
            ]
        )
        for role, stats in sorted(receipt.usage_by_role.items()):
            lines.append(
                f"| `{role}` | {stats.get('input_tokens', 0)} | "
                f"{stats.get('output_tokens', 0)} | {stats.get('cached_tokens', 0)} |"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def write_pr_receipt(
    receipt: PRReceipt,
    out_dir: Path,
    *,
    title: str = "",
    summary: str = "",
    json_filename: str = "pr-receipt.json",
    md_filename: str = "pr-body.md",
) -> tuple[Path, Path]:
    """Atomically write PR receipt JSON and Markdown inside ``out_dir``."""
    target_dir = Path(out_dir).resolve()
    json_path = target_dir / json_filename
    md_path = target_dir / md_filename
    _write_atomic(json_path, json.dumps(receipt.to_dict(), indent=2, sort_keys=True) + "\n")
    _write_atomic(md_path, render_pr_markdown(receipt, title=title, summary=summary))
    return json_path, md_path
