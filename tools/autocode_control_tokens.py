"""Private CLI transport for controller tokens; no token grants authority by itself.

Callers keep the returned environment separate from public command records. The
CLI resolves only an explicitly supplied ``-``; provider/test environments must
always withhold CONTROL_TOKEN_ENV_VARS, including explicit pass-through requests.
"""

from collections.abc import Mapping, Sequence

TOKEN_ENV_VARS = {
    "resolver_token": "AUTOCODE_RESOLVER_TOKEN",
    "reconcile_only": "AUTOCODE_RECONCILE_ONLY_TOKEN",
    "job_retry_token": "AUTOCODE_JOB_RETRY_TOKEN",
    "approve_goal": "AUTOCODE_APPROVE_GOAL_TOKEN",
    "changeset_token": "AUTOCODE_CHANGESET_TOKEN",
    "review_token": "AUTOCODE_REVIEW_TOKEN",
    "expected_goal_token": "AUTOCODE_EXPECTED_GOAL_TOKEN",
    "expected_recovery_token": "AUTOCODE_EXPECTED_RECOVERY_TOKEN",
}
CHECKPOINT_TOKEN_ENV_VARS = {"expected_token": "AUTOCODE_CHECKPOINT_EXPECTED_TOKEN"}
CONTROL_TOKEN_ENV_VARS = frozenset(
    (*TOKEN_ENV_VARS.values(), *CHECKPOINT_TOKEN_ENV_VARS.values(), "AUTOCODE_COORDINATION_TOKEN")
)
CALLER_ENV_VAR = "AUTOCODE_CALLER"
OUTER_CALLER_ENV_VARS = CONTROL_TOKEN_ENV_VARS | {CALLER_ENV_VAR}


def without_caller_env(environ: Mapping[str, str]) -> dict[str, str]:
    """Return a copy without outer caller metadata or private controller tokens."""
    return {name: value for name, value in environ.items() if name.upper() not in OUTER_CALLER_ENV_VARS}


def resolve_placeholders(args, parser, environ: Mapping[str, str], *, fields=TOKEN_ENV_VARS) -> None:
    """Resolve explicit selectors only; ambient variables never select an action."""
    # An AutoResolver token is the digest of the saved run's own request, so a `-` selector on a
    # command that names the run needs no environment value: autocode_run_actions.handle reads it
    # back after loading, and no shown command carries the value (#2958). An environment value,
    # when there is one, still resolves here.
    deferred = (
        fields is TOKEN_ENV_VARS
        and getattr(args, "resolver_token", None) == "-"
        and not environ.get(TOKEN_ENV_VARS["resolver_token"])
        and bool(getattr(args, "run_dir", None))
    )
    if deferred:
        args.resolver_token = None
    for attribute, variable in fields.items():
        if getattr(args, attribute, None) == "-":
            value = environ.get(variable)
            if not value:
                parser.error(f"token value `-` requires {variable} in the environment")
            setattr(args, attribute, value)
    if deferred:
        args.resolver_token = "-"


def validate_recovery_selector(args, parser) -> None:
    """A private recovery token may bind only an existing saved recovery action."""
    if args.expected_recovery_token is not None and (
        not args.run_dir
        or not (args.resume_paused or args.abandon_stage or args.planning_review_call_limit is not None)
    ):
        parser.error(
            "--expected-recovery-token requires a saved run and an explicit resume, abandon, or planning-allowance action"
        )


def private_command(command: Sequence[str], *, argument_offset: int = 0) -> tuple[list[str], dict[str, str]]:
    """Copy a CLI command with tokens replaced by ``-`` and a private launch map.

    argument_offset skips the executable/runner prefix. Generic --token and
    --expected-token belong only to their exact subcommands. Respect argparse's
    end-of-options marker and last-value behavior; leave malformed options for the
    parser to reject. No caller or ambient environment is changed here.
    """
    result = list(command)
    arguments = result[argument_offset:]
    if arguments[:1] == ["checkpoint"]:
        fields = CHECKPOINT_TOKEN_ENV_VARS
    else:
        fields = TOKEN_ENV_VARS
    flags = {"--" + attribute.replace("_", "-"): variable for attribute, variable in fields.items()}
    private: dict[str, str] = {}
    index = argument_offset
    while index < len(result):
        word = result[index]
        if word == "--":
            break
        flag, separator, value = word.partition("=")
        variable = flags.get(flag)
        if variable is None:
            if flag.startswith("--") and any(full.startswith(flag) for full in flags):
                raise ValueError(f"Use the full controller token option instead of {flag}")
            index += 1
            continue
        if not separator:
            if index + 1 >= len(result):
                break
            value = result[index + 1]
            if value.startswith("-") and value != "-":
                index += 1
                continue
        # A last explicit '-' continues to use the caller's environment, not a
        # literal value from an earlier occurrence of this same option.
        private.pop(variable, None)
        if value and value != "-":
            private[variable] = value
            if separator:
                result[index] = flag + "=-"
            else:
                result[index + 1] = "-"
        index += 1 if separator else 2
    return result, private
