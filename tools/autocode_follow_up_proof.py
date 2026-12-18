"""Fresh preservation checks against an authenticated completed turn's source.

The run's original regression reference never changes. A new follow-up guard
also needs the delivered code it promises to preserve, rather than the earlier
buggy code. A historical checkpoint supplies source only, never a PASS receipt.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_acceptance_provenance as provenance
    from . import autocode_code_checkpoints as checkpoints
    from . import autocode_command_receipt as command_receipt
    from . import autocode_contract_identity as contracts
    from . import autocode_follow_up as follow_up
    from . import autocode_scratch_location as scratch_location
    from . import autocode_source_binding as source_binding
    from . import autocode_test_cases as test_cases
    from . import autocode_util as util
except ImportError:
    import autocode_acceptance_provenance as provenance
    import autocode_code_checkpoints as checkpoints
    import autocode_command_receipt as command_receipt
    import autocode_contract_identity as contracts
    import autocode_follow_up as follow_up
    import autocode_scratch_location as scratch_location
    import autocode_source_binding as source_binding
    import autocode_test_cases as test_cases
    import autocode_util as util


def context(state: RunState, workspace, run_dir, cases):
    """Bind only new guards to the exact previously completed source, or refuse."""
    if not state.get("turns"):
        return None
    previous = provenance.prior_contract(state)
    if previous is None or not contracts.approved(state):
        return None
    old = {row["id"]: row for row in previous["body"].get("acceptance_criteria", [])}
    current_contract = state.get("goal_contract") or {}
    current = {row["id"]: row for row in current_contract["body"].get("acceptance_criteria", [])}
    guards = [row for row in cases if row.get("kind") == "preserve" and row["id"] in current and row["id"] not in old]
    if not guards:
        return None
    result = {"cases": guards, "previous_contract": contracts.token(previous)}
    try:
        review = follow_up.review_findings(state, workspace=workspace)
        if review and review.get("patch_sha256"):
            if Path(run_dir).resolve() != Path(state["run_dir"]).resolve():
                raise ValueError("review belongs to another run")
            return {
                **result,
                "commit": state["base_commit"],
                "source_revision": review["source_revision"],
                "patch_sha256": review["patch_sha256"],
                "patch": str(Path(workspace) / review["change_patch"]),
            }
        turn = state["turns"][-1]
        stages = state.get("stages", [])[: turn["stage_index"]]
        last = next(row["source_revision"] for row in reversed(stages) if row.get("source_revision"))
        rows = [
            row
            for row in state.get("code_checkpoints", [])
            if row.get("available")
            and row.get("contract_hash") == previous["hash"]
            and row.get("source_revision") == last
        ]
        if len(rows) != 1:
            raise ValueError("no unique source checkpoint matches the completed turn")
        row = rows[0]
        path = Path(row["receipt"])
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(Path(run_dir).resolve()):
            raise ValueError("checkpoint receipt is not a regular file in this run")
        if util.file_hash(path) != row["receipt_sha256"]:
            raise ValueError("checkpoint receipt changed")
        saved = util.read(path)
        if any(saved.get(key) != row.get(key) for key in ("id", "commit", "contract_hash", "source_revision")):
            raise ValueError("checkpoint identity changed")
        if saved.get("run_dir") != str(Path(run_dir).resolve()) or saved.get("workspace") != str(
            Path(workspace).resolve()
        ):
            raise ValueError("checkpoint belongs to another run or workspace")
        if saved["source"].get("revision") != last or checkpoints.tree_files(
            workspace, saved["commit"]
        ) != checkpoints.content_files(saved["source"]):
            raise ValueError("checkpoint source cannot be verified")
        result.update(commit=saved["commit"], receipt_sha256=row["receipt_sha256"], source_revision=last)
    except (KeyError, StopIteration, OSError, ValueError, TypeError) as error:
        result["error"] = "Follow-up preservation baseline cannot be verified: " + str(error)
    return result


def collect(context, workspace, out, result, framework, *, verify, dependencies, inputs, timeout, run_dir=None):
    """Run today's tests on prior delivered source; unrelated new tests may fail."""
    if context.get("error"):
        return {"error": context["error"]}
    if context.get("patch_sha256"):
        # Today's regression command already ran these tests on the exact reviewed change.
        receipt = result.get("checks", {}).get("regression_on_base")
        if receipt and result.get("base") == context["commit"] and result.get("base_patch") == context["patch"]:
            return receipt
        return {"error": "No fresh regression results on the reviewed change"}
    if framework is None:
        return {"error": "Follow-up preservation needs a named-test framework"}
    tests = result.get("test_files") or []
    command = (result.get("commands") or {}).get("regression")
    if not tests or not command:
        return {"error": "Follow-up preservation has no current targeted tests"}
    tree = scratch_location.relocate(Path(out) / "follow-up-baseline")
    ownership_uncertain = False
    try:
        verify.make_tree(
            workspace,
            context["commit"],
            tree,
            workspace,
            {path: "modified" for path in tests},
            dependencies_from=dependencies,
            ignored_inputs=inputs,
        )
        return verify.run_suite(
            framework,
            command,
            tree,
            out,
            "follow-up-baseline",
            timeout=timeout,
            source_workspace=workspace,
            source_run_dir=run_dir,
        )
    except command_receipt.OwnershipUncertain:
        ownership_uncertain = True
        raise
    finally:
        if not ownership_uncertain and tree.exists():
            verify.remove_tree(workspace, tree)


def apply(proof, context, receipt, result, *, refused=None):
    """Add fresh pass-before/pass-after evidence without changing original flips."""
    proof["follow_up_baseline"] = {key: value for key, value in context.items() if key != "cases"}
    proof.setdefault("case_tests", {})
    results = receipt.get("results") or {}
    refused = refused or {}
    command_failure = receipt.get("exit_code") not in (0, 1) or (
        receipt.get("exit_code") == 1 and not results.get("failed")
    )
    source_reasons = source_binding.reasons({"baseline": receipt})
    invalid = (
        not command_receipt.completed(receipt)
        or receipt.get("error")
        or receipt.get("timed_out")
        or not results.get("complete")
        or results.get("collection_errors")
        or command_failure
        or bool(source_reasons)
    )
    for case in context["cases"]:
        cid = case["id"]
        framework = proof.get("framework") or {}
        framework = framework.get("name") if isinstance(framework, dict) else framework
        before = test_cases.match_cases(
            [case], [test for test in results.get("passed") or [] if test not in refused], framework=framework
        )[cid]
        candidate = set(proof.get("pass_to_pass") or []) | set(proof.get("fail_to_pass") or [])
        matches = [test for test in before if test in candidate]
        candidate_tests = set(test_cases.match_cases([case], sorted(candidate), framework=framework)[cid])
        missing = candidate_tests - set(before)
        denied = candidate_tests & set(refused)
        before_failed = test_cases.match_cases(
            [case], [*(results.get("failed") or []), *(results.get("skipped") or [])], framework=framework
        )[cid]
        broken = test_cases.match_cases([case], result.get("failed_on_candidate") or [], framework=framework)[cid]
        proof["case_tests"][cid] = matches if not invalid and not broken and not before_failed and not missing else []
        if invalid:
            proof.setdefault("unverified", []).append(
                f"Follow-up guard {cid} has no complete fresh baseline check: "
                + ("; ".join(source_reasons) if source_reasons else receipt.get("error") or "test execution incomplete")
            )
        elif denied or not matches or broken or before_failed:
            proof.setdefault("failures", []).append(
                f"Follow-up guard {cid} must pass on the completed turn's source and on the current candidate"
            )
        elif missing:
            proof.setdefault("unverified", []).append(
                f"Follow-up guard {cid} has candidate variants missing from its fresh baseline: "
                + ", ".join(sorted(missing))
            )
    if proof.get("failures"):
        proof["verdict"] = "FAIL"
    elif proof.get("unverified"):
        proof["verdict"] = "UNVERIFIED"
