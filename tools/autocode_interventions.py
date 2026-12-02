"""Durable intervention submissions and runner-owned inbox consumption."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .autocode_run_state import RunState

import argparse
import contextlib
import json
import time
from pathlib import Path
from typing import Any

try:
    from . import autocode_goals as goals
    from . import autocode_message_context as message_context
    from . import autocode_util as util
except ImportError:
    import autocode_goals as goals
    import autocode_message_context as message_context
    import autocode_util as util


INBOX_VERSION = 1
LOCK_TIMEOUT_SECONDS = 1.0
INBOX_NAME = "interventions.json"
LOCK_NAME = "interventions.lock"
PENDING_ADMISSION_REASON = "Queued intervention must be applied before this action; explicitly continue."


def pending_admission_pause(status, reason) -> bool:
    """Recognize only our queued-inbox boundary, never an unreadable inbox or other hold."""
    return status == "PAUSED_INTERVENTION_PENDING" and reason == PENDING_ADMISSION_REASON


class InterventionError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _target(workspace: Path, run_dir: Path) -> tuple[Path, Path, dict[str, Any]]:
    try:
        workspace = Path(workspace).resolve(strict=True)
        run_dir = Path(run_dir).resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise InterventionError("target_unavailable", f"Target is unavailable: {error}") from error
    runs_dir = (workspace / ".autocode" / "runs").resolve(strict=False)
    if not workspace.is_dir() or not (workspace / ".git").exists():
        raise InterventionError("invalid_workspace", f"Workspace is not a Git repository: {workspace}")
    if not runs_dir.is_dir() or not runs_dir.is_relative_to(workspace):
        raise InterventionError("invalid_runs_directory", "Workspace .autocode/runs escapes its canonical workspace")
    if not run_dir.is_dir() or not run_dir.is_relative_to(runs_dir):
        raise InterventionError("invalid_run_directory", "Run directory must be contained by workspace .autocode/runs")
    state_path = run_dir / "state.json"
    if state_path.is_symlink() or not state_path.is_file() or state_path.resolve().parent != run_dir:
        raise InterventionError(
            "invalid_checkpoint", "Run state.json must be a regular file directly inside the run directory"
        )
    try:
        state = json.loads(state_path.read_text())
    except (OSError, json.JSONDecodeError) as error:
        raise InterventionError("invalid_checkpoint", f"Run state.json cannot be read: {error}") from error
    if not isinstance(state, dict) or state.get("workspace") != str(workspace):
        raise InterventionError(
            "checkpoint_workspace_mismatch", "Checkpoint workspace does not match the canonical workspace"
        )
    return workspace, run_dir, state


def _paths(run_dir: Path) -> tuple[Path, Path]:
    inbox = run_dir / INBOX_NAME
    lock = run_dir / LOCK_NAME
    if inbox.is_symlink() or lock.is_symlink():
        raise InterventionError("inbox_escape", "Intervention inbox or lock must not be a symlink")
    return inbox, lock


def _empty() -> dict[str, Any]:
    return {"version": INBOX_VERSION, "requests": []}


def _read_inbox(inbox: Path) -> dict[str, Any]:
    if not inbox.exists():
        return _empty()
    try:
        value = json.loads(inbox.read_text())
    except (OSError, json.JSONDecodeError) as error:
        raise InterventionError("corrupt_inbox", f"Intervention inbox cannot be read: {error}") from error
    if (
        not isinstance(value, dict)
        or value.get("version") != INBOX_VERSION
        or not isinstance(value.get("requests"), list)
    ):
        raise InterventionError("unsupported_inbox", "Intervention inbox has an unsupported version or shape")
    seen_ids = set()
    for request in value["requests"]:
        if (
            not isinstance(request, dict)
            or not isinstance(request.get("id"), str)
            or not request["id"]
            or request.get("kind") not in {"feedback", "message", "pause", "stop"}
            or not isinstance(request.get("text"), str)
            or not isinstance(request.get("order"), int)
            or isinstance(request["order"], bool)
            or request["order"] < 1
            or not isinstance(request.get("submitted_at"), str)
            or request.get("observed_goal_token") is not None
            and not isinstance(request["observed_goal_token"], str)
            or request.get("boundary_pause_requested") is not True
            or "now" in request
            and (request["now"] is not True or request["kind"] not in ("pause", "message"))
            or request["id"] in seen_ids
        ):
            raise InterventionError("corrupt_inbox", "Intervention inbox has an invalid or duplicate request record")
        seen_ids.add(request["id"])
    return value


@contextlib.contextmanager
def _locked_inbox(lock: Path) -> Any:
    try:
        handle = lock.open("a+")
    except OSError as error:
        raise InterventionError("inbox_unavailable", f"Intervention inbox lock is unavailable: {error}") from error
    try:
        deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
        while True:
            try:
                util.lock_file(handle)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise InterventionError(
                        "lock_timeout", "Intervention inbox is busy; retry after a short wait"
                    ) from None
                time.sleep(0.05)
        # Unlock only a lock this handle took: Windows refuses to unlock one it never held.
        try:
            yield
        finally:
            util.unlock_file(handle)
    finally:
        handle.close()


def _payload(request_id: str, kind: str, text: str, now: bool = False) -> dict[str, Any]:
    if not isinstance(request_id, str) or not request_id:
        raise InterventionError("invalid_request_id", "Request ID must be a nonempty string")
    if kind not in {"feedback", "message", "pause", "stop"}:
        raise InterventionError("invalid_kind", "Intervention kind must be feedback, message, pause or stop")
    if not isinstance(text, str) or (kind in {"feedback", "message"} and not text.strip()):
        raise InterventionError("invalid_text", "Feedback text must be a nonempty string")
    if kind == "pause" and text:
        raise InterventionError("invalid_text", "Pause requests do not accept feedback text")
    if kind == "stop" and text:
        raise InterventionError("invalid_text", "Stop requests do not accept feedback text")
    if now and kind not in {"pause", "message"}:
        raise InterventionError("invalid_now", "Only a pause or a message can end the current step now")
    return {"id": request_id, "kind": kind, "text": text, **({"now": True} if now else {})}


def _original_receipt(receipt: dict[str, Any]) -> dict[str, Any]:
    """Exclude runner-owned application metadata from the submitter's receipt."""
    return {key: value for key, value in receipt.items() if key not in {"applied_at", "resumed_at"}}


def submit(
    workspace: Path, run_dir: Path, *, request_id: str, kind: str, text: str, context=None, now: bool = False
) -> dict[str, Any]:
    """Persist one request, or return the original receipt for an identical retry.

    ``now`` (a pause or a message) also ends the step that is running, instead of waiting for it to finish
    (#3263). A message sent now is answered as soon as the step has ended, with no pause (#3259)."""
    workspace, run_dir, state = _target(workspace, run_dir)
    payload = _payload(request_id, kind, text, now)
    try:
        context = message_context.checked(context)
    except ValueError as error:
        raise InterventionError("invalid_context", str(error)) from error
    if context is not None:
        if kind != "message":
            raise InterventionError("invalid_context", "Only a conversation message accepts task context")
        payload["context"] = context
    inbox, lock = _paths(run_dir)
    with _locked_inbox(lock):
        document = _read_inbox(inbox)
        existing = next((item for item in document["requests"] if item.get("id") == request_id), None)
        if existing is not None:
            if (
                {key: existing.get(key) for key in payload} != payload
                or existing.get("now") != payload.get("now")
                or existing.get("context") != context
            ):
                raise InterventionError("request_conflict", "Request ID is already used by a different payload")
            return {
                "version": INBOX_VERSION,
                "operation": "submit",
                "accepted": True,
                "idempotent": True,
                "consumer": "pending_only",
                "receipt": existing,
            }
        # The owner may have consumed this ID while this submitter waited for the
        # inbox lock, so inspect its just-committed authoritative ledger here.
        _, _, current_state = _target(workspace, run_dir)
        applied = next(
            (
                item
                for item in current_state.get("applied_interventions", [])
                if isinstance(item, dict) and item.get("id") == request_id
            ),
            None,
        )
        if applied is not None:
            if (
                {key: applied.get(key) for key in payload} != payload
                or applied.get("now") != payload.get("now")
                or applied.get("context") != context
            ):
                raise InterventionError("request_conflict", "Request ID is already used by a different payload")
            return {
                "version": INBOX_VERSION,
                "operation": "submit",
                "accepted": True,
                "idempotent": True,
                "consumer": "already_applied",
                "receipt": _original_receipt(applied),
            }
        if (
            context is not None
            and (current_state.get("intervention_capability") or {}).get("supports_message_context") is not True
        ):
            raise InterventionError("context_unavailable", "This run cannot accept task conversation context")
        if kind == "message" and (
            (
                not (current_state.get("settings") or {}).get("spec_first")
                and (context or {}).get("kind") != "coordinated_plan"
            )
            or (current_state.get("intervention_capability") or {}).get("supports_messages") is not True
            or current_state.get("status") == "TASK_COMPLETE"
            or any(item.get("kind") == "stop" for item in current_state.get("applied_interventions", []))
        ):
            raise InterventionError("message_unavailable", "This run cannot accept a live conversation message")
        contract = current_state.get("goal_contract")
        try:
            token = goals.token(contract) if isinstance(contract, dict) else None
        except (KeyError, TypeError):
            # A malformed optional contract must not turn a safe submission failure
            # into an uncaught traceback or claim an authorization token.
            token = None
        history = document["requests"] + current_state.get("applied_interventions", [])
        order = 1 + max(
            (item.get("order", 0) for item in history if isinstance(item, dict) and type(item.get("order")) is int),
            default=0,
        )
        receipt = {
            **payload,
            **({"message_id": "run-message-" + request_id} if kind == "message" else {}),
            "order": order,
            "submitted_at": util.now(),
            "observed_goal_token": token,
            "boundary_pause_requested": True,
        }
        document["requests"].append(receipt)
        try:
            util.atomic_json(inbox, document)
        except OSError as error:
            raise InterventionError("write_failed", f"Intervention inbox update failed: {error}") from error
    return {
        "version": INBOX_VERSION,
        "operation": "submit",
        "accepted": True,
        "idempotent": False,
        "consumer": "pending_only",
        "receipt": receipt,
    }


def stop_now_requested(run_dir: Path) -> bool:
    """Whether a pause or a message that ends the running step now waits in the inbox (#3263, #3259).

    Read by the stage supervisor while a provider runs, without the inbox lock: the inbox is replaced
    atomically, and an unreadable one holds no request, so it reads as none."""
    try:
        inbox, _ = _paths(Path(run_dir))
        requests = _read_inbox(inbox)["requests"]
    except (InterventionError, OSError):
        return False
    return any(request.get("kind") in ("pause", "message") and request.get("now") is True for request in requests)


def inspect(workspace: Path, run_dir: Path) -> dict[str, Any]:
    """Read the inbox without creating storage, locks, or task state."""
    _, run_dir, _ = _target(workspace, run_dir)
    inbox, _ = _paths(run_dir)
    document = _read_inbox(inbox)
    return {
        "version": INBOX_VERSION,
        "operation": "inspect",
        "run_dir": str(run_dir),
        "consumer": "pending_only",
        "pending_count": len(document["requests"]),
        "requests": document["requests"],
    }


def withdraw(workspace: Path, run_dir: Path, *, request_id: str) -> dict[str, Any]:
    """Remove one unconsumed pending intervention from the inbox."""
    if not isinstance(request_id, str) or not request_id:
        raise InterventionError("invalid_request_id", "Request ID must be a nonempty string")
    workspace, run_dir, _ = _target(workspace, run_dir)
    inbox, lock = _paths(run_dir)
    with _locked_inbox(lock):
        document = _read_inbox(inbox)
        match = next((item for item in document["requests"] if item.get("id") == request_id), None)
        if match is None:
            _, _, current_state = _target(workspace, run_dir)
            applied = next(
                (
                    item
                    for item in current_state.get("applied_interventions", [])
                    if isinstance(item, dict) and item.get("id") == request_id
                ),
                None,
            )
            if applied is not None:
                raise InterventionError(
                    "already_applied", f"Intervention {request_id!r} was already consumed and cannot be withdrawn"
                )
            raise InterventionError("request_not_found", f"No pending intervention with request ID {request_id!r}")
        document["requests"] = [item for item in document["requests"] if item.get("id") != request_id]
        try:
            util.atomic_json(inbox, document)
        except OSError as error:
            raise InterventionError("write_failed", f"Intervention inbox update failed: {error}") from error
    return {
        "version": INBOX_VERSION,
        "operation": "withdraw",
        "withdrawn": True,
        "request_id": request_id,
        "receipt": match,
        "pending_count": len(document["requests"]),
    }


@contextlib.contextmanager
def serialized(run_dir: Path):
    """Order submission against short runner commits, never provider execution."""
    _, lock = _paths(run_dir)
    with _locked_inbox(lock):
        yield


def pending(run_dir: Path):
    """Read pending requests for an already validated runner-owned target."""
    inbox, _ = _paths(run_dir)
    return _read_inbox(inbox)["requests"]


@contextlib.contextmanager
def admission(run_dir: Path):
    """Authorize one launch/commit only if no intervention was accepted first."""
    try:
        with serialized(run_dir):
            inbox, _ = _paths(run_dir)
            if _read_inbox(inbox)["requests"]:
                raise util.Paused(
                    "PAUSED_INTERVENTION_PENDING",
                    PENDING_ADMISSION_REASON,
                )
            yield
    except InterventionError as error:
        raise util.Paused("PAUSED_INTERVENTION_PENDING", str(error)) from error


def consume(
    run_dir: Path,
    state: RunState,
    *,
    write_state: Any,
    apply_feedback: Any,
    apply_message: Any = None,
    before_commit: Any = None,
    lock_held: bool = False,
) -> list[dict[str, Any]]:
    """Apply requests through the workspace-lock owner, then acknowledge them.

    The authoritative state ledger is written while holding the short inbox lock before
    requests are removed. A crash before that write leaves the inbox intact; a crash
    after it is recovered by recognizing the ledger and retrying only acknowledgement.
    """
    inbox, lock = _paths(run_dir)
    with contextlib.nullcontext() if lock_held else _locked_inbox(lock):
        document = _read_inbox(inbox)
        requests = sorted(document["requests"], key=lambda item: item["order"])
        applied = state.setdefault("applied_interventions", [])
        applied_ids = {item.get("id") for item in applied if isinstance(item, dict)}
        new = [item for item in requests if item["id"] not in applied_ids]
        if new:
            for receipt in new:
                applied_receipt = {**receipt, "applied_at": util.now()}
                if receipt["kind"] == "feedback":
                    apply_feedback(receipt, applied_receipt)
                elif receipt["kind"] == "message":
                    if apply_message is None:
                        raise InterventionError(
                            "unsupported_message", "This consumer cannot apply conversation messages"
                        )
                    apply_message(receipt, applied_receipt)
                applied.append(applied_receipt)
            if before_commit is not None:
                before_commit(new)
            state["intervention_ack_pending"] = [item["id"] for item in requests]
            write_state()
        if requests:
            document["requests"] = []
            try:
                util.atomic_json(inbox, document)
            except OSError as error:
                raise InterventionError(
                    "acknowledgement_failed", f"Intervention acknowledgement failed: {error}"
                ) from error
            state.pop("intervention_ack_pending", None)
            write_state()
        elif (
            (ack_pending := state.get("intervention_ack_pending"))
            and isinstance(ack_pending, list)
            and all(request_id in applied_ids for request_id in ack_pending)
        ):
            # A crash after clearing the inbox but before this final state write leaves
            # only an obsolete acknowledgement marker. Clear it during owner recovery.
            state.pop("intervention_ack_pending", None)
            write_state()
        return new


def cli(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Submit or inspect pending Autocode interventions")
    commands = parser.add_subparsers(dest="operation", required=True)
    submit_parser = commands.add_parser("submit", help="Queue a feedback, message, pause or stop request for a run")
    submit_parser.add_argument("--workspace", required=True, type=Path, help="Project directory")
    submit_parser.add_argument("--run-dir", required=True, type=Path, help="The saved run")
    submit_parser.add_argument(
        "--request-id", required=True, help="Stable ID of this request, so a repeat is recognized"
    )
    submit_parser.add_argument(
        "--kind", required=True, choices=("feedback", "message", "pause", "stop"), help="What is requested"
    )
    submit_parser.add_argument("--text", default="", help="The feedback text")
    submit_parser.add_argument(
        "--now",
        action="store_true",
        help=(
            "With --kind pause or message: end the step that is running now, keeping its partial work and logs;"
            " a message is then answered at once, with no pause"
        ),
    )
    submit_parser.add_argument(
        "--context-file", type=Path, help="Bounded public participant evidence for a task conversation"
    )
    submit_parser.add_argument("--json", action="store_true", help="Print the receipt as JSON")
    inspect_parser = commands.add_parser("inspect", help="List the pending interventions of a run")
    inspect_parser.add_argument("--workspace", required=True, type=Path, help="Project directory")
    inspect_parser.add_argument("--run-dir", required=True, type=Path, help="The saved run")
    inspect_parser.add_argument("--json", action="store_true", help="Print the listing as JSON")
    withdraw_parser = commands.add_parser("withdraw", help="Remove a pending unconsumed intervention from the inbox")
    withdraw_parser.add_argument("--workspace", required=True, type=Path, help="Project directory")
    withdraw_parser.add_argument("--run-dir", required=True, type=Path, help="The saved run")
    withdraw_parser.add_argument("--request-id", required=True, help="Request ID of the pending intervention to remove")
    withdraw_parser.add_argument("--json", action="store_true", help="Print the withdrawal result as JSON")
    args = parser.parse_args(argv)
    try:
        if args.operation == "submit":
            context = None
            if args.context_file:
                try:
                    with args.context_file.open("rb") as source:
                        data = source.read(message_context.MAX_BYTES + 1)
                    if len(data) > message_context.MAX_BYTES:
                        raise ValueError("Context file exceeds the public evidence size")
                    context = json.loads(data)
                    if context is None:
                        raise ValueError("Context file must contain a task context")
                except (OSError, ValueError) as error:
                    raise InterventionError("invalid_context", str(error)) from error
            result = submit(
                args.workspace,
                args.run_dir,
                request_id=args.request_id,
                kind=args.kind,
                text=args.text,
                context=context,
                now=args.now,
            )
        elif args.operation == "withdraw":
            result = withdraw(args.workspace, args.run_dir, request_id=args.request_id)
        else:
            result = inspect(args.workspace, args.run_dir)
    except InterventionError as error:
        result = {
            "version": INBOX_VERSION,
            "operation": args.operation,
            "error": {"code": error.code, "message": str(error)},
        }
        print(json.dumps(result, indent=2, sort_keys=True))
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0
