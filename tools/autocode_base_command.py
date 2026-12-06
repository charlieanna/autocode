"""Run one planned command in a clean copy of the base revision (#3160).

The clean replay (autocode_check_replay) runs a planned check on the candidate in a copy that
autocode_verify.scratch_run makes; when that check fails, autocode_base_attribution compares it with the
same command on the base revision, run here the same way: a detached worktree of the base with the run's
dependencies, ignored launch inputs and joint inputs, the workspace's path replaced by the copy's, and a
review follow-up's reviewed change applied as the proof applies it. The copy is removed afterwards.

The command itself runs as scratch_run runs it (autocode_verify.check_in_tree): a test runner the runner
recognizes is instrumented to name its tests (``go test -json``, a node or Jest reporter, a JUnit report).
Run raw, the base's output had another format than the candidate's and named no test, so nothing that
compared the two could ever find them equal (the protected-test replay on cobra, Go).
"""

from __future__ import annotations

from pathlib import Path

try:
    from . import autocode_joint_inputs as joint_inputs
    from . import autocode_scratch_location as scratch_location
    from . import autocode_verify as verify
except ImportError:
    import autocode_joint_inputs as joint_inputs
    import autocode_scratch_location as scratch_location
    import autocode_verify as verify


def run(
    workspace,
    run_dir,
    *,
    base,
    command,
    timeout=verify.DEFAULT_TIMEOUT,
    base_patch=None,
    dependencies_from=None,
    ignored_inputs=None,
    python=None,
    test_overlay=(),
    source_run_dir=None,
) -> dict:
    """``command``'s receipt from a clean copy of ``base``, naming that copy as ``tree`` so its output and
    per-test ``results`` can be compared with the candidate's (autocode_base_attribution.judge,
    autocode_protected_oracles). ``python`` is the run's recorded interpreter, used only where the check
    detects the project's runner, as scratch_run uses it."""
    workspace, run_dir = Path(workspace), Path(run_dir)
    overlay = (
        {
            path: change
            for path, change in verify.changed_files(workspace, base, source_paths=test_overlay).items()
            if path in test_overlay
        }
        if test_overlay
        else {}
    )
    tree = verify.make_tree(
        workspace,
        base,
        scratch_location.scratch_root(run_dir) / "base",
        workspace,
        overlay,
        dependencies_from=dependencies_from or workspace,
        patch=base_patch,
        ignored_inputs=ignored_inputs,
    )
    try:
        joint_inputs.copy(workspace, tree)
        receipt = verify.check_in_tree(
            workspace, tree, run_dir, command, timeout=timeout, python=python, source_run_dir=source_run_dir
        )
    finally:
        verify.remove_tree(workspace, tree)
    return {**receipt, "error": receipt.get("error") or "", "tree": str(tree)}
