"""Sealed-plan schema and policy for explicit local atomic Git delivery."""

import re

SCHEMA = {
    "type": ["object", "null"],
    "additionalProperties": False,
    "required": ["kind", "message"],
    "properties": {
        "kind": {"type": "string", "enum": ["atomic_commit"]},
        "message": {"type": "string", "minLength": 1},
    },
    "description": "Null when no local commit is requested. Required when the requested plan promises a local atomic commit. The controller commits only approved scoped changes after verification, then independently verifies the committed revision. No push or merge authority.",
}
ALLOWED_WORKFLOWS = (None, "build", "bugfix", "design", "review", "discuss")


def requirement(body):
    """Prose can refuse legacy completion, but can never authorize a Git write."""
    spec = body.get("git_delivery")
    if spec is not None:
        if (
            not isinstance(spec, dict)
            or set(spec) != {"kind", "message"}
            or spec["kind"] != "atomic_commit"
            or not isinstance(spec["message"], str)
            or not spec["message"].strip()
            or "\x00" in spec["message"]
        ):
            raise ValueError("Git delivery requires an atomic_commit kind and a nonempty commit message")
        return spec
    for key in ("technical_approach", "deliverables", "constraints"):
        entries = body.get(key)
        if not isinstance(entries, list):
            continue
        for text in entries:
            if not isinstance(text, str):
                continue
            for sentence in re.split(r"[.\n]", text):
                if re.search(r"\b(?:atomic|single) commit\b", sentence, re.I) and not re.search(
                    r"\b(?:no|not|never|without)\b", sentence, re.I
                ):
                    raise ValueError(
                        "The plan promises a commit without structured git_delivery authority; revise and approve the plan before completion"
                    )
    return None


def delivery_refusal(
    body,
    *,
    workflow_kind=None,
    review_only: bool = False,
    read_only_discussion: bool = False,
    workflow_mode=None,
) -> str | None:
    """Why ``body``'s Git delivery authority or commit promise is refused for this run, or None."""
    if not isinstance(body, dict):
        return None
    try:
        spec = requirement(body)
    except ValueError as error:
        return str(error)
    if spec is None:
        return None
    if review_only:
        return "Atomic Git delivery is not permitted in a Review only (--review-only) run; set git_delivery to null"
    if read_only_discussion:
        return (
            "Atomic Git delivery is not permitted in a read-only discussion with no file changes; "
            "set git_delivery to null"
        )
    if workflow_mode == "glm_final_audit_v2" or workflow_kind not in ALLOWED_WORKFLOWS:
        return "Atomic Git delivery requires a file-writing build, bugfix, design, review or discuss workflow"
    return None
