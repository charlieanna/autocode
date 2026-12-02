"""`autocode stages`: see and change the model and reasoning level each stage of a new task runs.

The person chooses once (``autocode setup`` asks, or ``autocode stages choose``) and AutoCode keeps
the choice for every new task, per backend (owner decision 2026-10-30, autocode_stage_choices).
With no action it lists each stage: what it does, the model and level it runs and whether that is
the person's choice or the default. ``choose`` walks the stages in a terminal, one numbered list
per stage with advice on what suits it, after asking which models AutoCode may use at all. ``set`` and
``reset`` change one stage without asking, ``models`` shows or changes which models AutoCode may use
(``--allow MODEL``, repeatable, or ``--allow-all``), and ``--json`` returns the view clients render as
one dropdown per stage, with the ``set``, ``reset`` and ``models.set`` argument arrays they take.

Layer: interface over autocode_stage_choices. It launches no model and reads no credential.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from .autocode_run_state import RunState

try:
    from . import autocode_connected_engine as connected_engine
    from . import autocode_names as names
    from . import autocode_project_config as project_config
    from . import autocode_providers as providers
    from . import autocode_route_fit as route_fit
    from . import autocode_route_suggestion as route_suggestion
    from . import autocode_run_stage_models as run_stage_models
    from . import autocode_stage_choices as stage_choices
    from .providers import env_prep
except ImportError:
    import autocode_connected_engine as connected_engine
    import autocode_names as names
    import autocode_project_config as project_config
    import autocode_providers as providers
    import autocode_route_fit as route_fit
    import autocode_route_suggestion as route_suggestion
    import autocode_run_stage_models as run_stage_models
    import autocode_stage_choices as stage_choices
    from providers import env_prep

# The job names a person may type for a stage, beside the route names the view uses.
ALIASES = {
    "planner": "planner",
    "plan-reviewer": "plan_reviewer",
    "builder": "builder",
    "tester": "tester",
    "completion-reviewer": "completion",
    "resolver": "task_planner",
    "task-planner": "task_planner",
}
STAGE_NAMES = (*stage_choices.ORDER, *ALIASES)
# Several stages in one `set`: each pick is checked against the table as it stands once all are saved (#3312).
SET_FLAG = "--stage"


def parser():
    result = argparse.ArgumentParser(prog="autocode stages", description=__doc__.split("\n\n")[0])
    result.add_argument(
        "action",
        nargs="?",
        choices=("list", "choose", "set", "reset", "models", "auto"),
        default="list",
        help="What to do",
    )
    result.add_argument(
        "stage",
        nargs="?",
        help=f"The stage to set or reset: {', '.join(STAGE_NAMES)}; for auto, off or shadow",
    )
    result.add_argument("--model", help="set: the model the stage runs, one the backend offers")
    result.add_argument(
        "--effort",
        help=f"set: its reasoning level, one the model takes ({stage_choices.OWN_DEFAULT} when it lists none)",
    )
    result.add_argument(
        "--backend",
        help="Claude Code (claude), Codex (codex), OpenCode (opencode) or Kilo (kilocode); default: new runs'",
    )
    result.add_argument(
        "--workspace", default=".", help="The project whose engine and stage-model settings count (default: here)"
    )
    result.add_argument(
        "--run-dir",
        help="list: the stages of this started run instead, with the models it runs now; it never changes them",
    )
    result.add_argument(
        SET_FLAG,
        dest="stage_pick",
        nargs=3,
        action="append",
        metavar=("STAGE", "MODEL", "EFFORT"),
        help="set: one more stage's model and level, saved with the others in one change (repeatable), so stages "
        "that check each other can move to new models together",
    )
    result.add_argument(
        stage_choices.CHAT_FLAG,
        nargs=3,
        action="append",
        metavar=("STAGE", "MODEL", "EFFORT"),
        help="list: a new chat's own model and level for one stage, shown and checked for that chat only; "
        "nothing is saved",
    )
    result.add_argument(
        "--allow",
        action="append",
        metavar="MODEL",
        help="models: a model AutoCode may use on the backend (repeatable, in the order stages should prefer); "
        "these become the only ones",
    )
    result.add_argument(
        "--allow-all", action="store_true", help="models: let AutoCode use every model the backend's accounts serve"
    )
    result.add_argument("--json", action="store_true", help="Print the stage view clients read")
    return result


def _default_backend(*, choose=None) -> str:
    default, origin = providers.default_choice()
    if origin != "built-in default":
        return default
    chosen = (choose or connected_engine.choose)()
    return chosen["id"] if chosen else "opencode"


def current_backend(workspace=".", *, choose=None) -> str:
    """The backend a new run in ``workspace`` takes, as the runner resolves it: the project's engine,
    else ``AUTOCODE_PROVIDER`` or ``default_provider``, else the connected backend, else OpenCode."""
    try:
        engine = project_config.read(workspace).get("engine", (None, None))[0]
    except (OSError, ValueError):
        engine = None
    if engine in ("codex", "claude", "agy", "gemini"):
        return engine
    return _default_backend(choose=choose)


def text(current) -> str:
    lines = [f"Stages on {current['label']} (your choices are kept in {current['file']}):"]
    for stage in current["stages"]:
        lines.append(f"  {stage['label']}: {_route(stage)}")
        lines.append(f"      {stage['does']}")
    if current["options_stop"]:
        lines.append(f"Models cannot be listed: {current['options_stop']}")
    lines.append("Change them with: autocode stages choose")
    return "\n".join(lines)


def models_text(current) -> str:
    """The models AutoCode may use on the view's backend, in words."""
    models = current.get("models") or {}
    if current["options_stop"]:
        return f"Models cannot be listed: {current['options_stop']}"
    listed = len(models.get("options") or ())
    if models.get("allowed") is None:
        return (
            f"AutoCode may use every model your {current['label']} accounts serve ({listed}). "
            "Limit it with: autocode stages models --allow MODEL --allow MODEL ..."
        )
    lines = [
        f"AutoCode may use {len(models['allowed'])} of the {listed} models your {current['label']} accounts serve:"
    ]
    lines += [f"  {model}" for model in models["allowed"]]
    lines.append("Change them with: autocode stages models --allow MODEL ...  (or --allow-all)")
    return "\n".join(lines)


def _route(stage) -> str:
    picked = stage.get("chat")
    if picked:
        return f"{picked['model']} at {picked['effort'] or 'its own default level'} (this chat)"
    configured = stage.get("configured")
    if configured:
        return f"{configured['model']} at {configured['effort'] or 'its own default level'} ({configured['source']})"
    chosen = stage["chosen"]
    if chosen:
        return f"{chosen['model']} at {chosen['effort'] or 'its own default level'} (your choice)"
    default = stage["default"]
    if default["model"] and not default["offered"]:
        return f"chosen from your accounts when a task starts ({default['model']} is not offered to them)"
    return f"{default['model']} at {default['effort'] or 'its own default level'} (default)"


def choose(backend, workspace=".", *, ask=input, out=print, file=None, resolve=None, discover=None) -> bool:
    """Ask for every stage in turn and save the answers together; True when they were saved.

    Enter keeps the bracketed model and level: the stage's choice, else its default, else the first
    model the stage may run. A stage is asked after the stages whose work it checks, so its list
    leaves out their models.
    """
    current = stage_choices.view(backend, workspace, file=file, resolve=resolve, discover=discover)
    if not current["options_stop"]:
        current = ask_models(
            backend, current, workspace, ask=ask, out=out, file=file, resolve=resolve, discover=discover
        )
    if current["options_stop"]:
        out(f"Cannot list {current['label']}'s models: {current['options_stop']}")
        return False
    if not current["stages"][0]["options"]:
        out(f"{current['label']} offers no model to your accounts yet; connect one, then run `autocode stages choose`.")
        return False
    out(f"Choose the model and reasoning level for each stage on {current['label']}. Enter keeps the one in brackets.")
    picks: dict = {}
    for stage in current["stages"]:
        role = stage["id"]
        decided = {other: model for other, (model, _effort) in picks.items()}
        rows = [
            (option, stage_choices.unavailable(role, option["model"], decided, backend=backend))
            for option in stage["options"]
        ]
        free = [option for option, why in rows if why is None]
        if not free:
            out(f"No model your accounts offer can run the {stage['label']} beside the stages chosen above.")
            return False
        keep, keep_effort = _keep(stage, free)
        out("")
        out(f"{stage['label']}: {stage['does']}")
        out(f"  Advice: {stage['advice']}")
        for number, (option, why) in enumerate(rows, 1):
            out(f"  {number}) {option['model']}{_facts(option)}" + (f"  (not available: {why})" if why else ""))
        model = _ask_model(stage, rows, keep, ask=ask, out=out)
        option = next(option for option, _why in rows if option["model"] == model)
        default_effort = keep_effort if model == keep["model"] else _nearest(stage, option)
        picks[role] = (model, _ask_effort(option, default_effort, ask=ask, out=out))
    saved = stage_choices.choose(backend, picks, workspace, file=file, resolve=resolve, discover=discover)
    out("")
    out(text(saved))
    return True


def ask_models(backend, current, workspace=".", *, ask=input, out=print, file=None, resolve=None, discover=None):
    """Ask which models AutoCode may use on ``backend``, save the answer and return the updated view.

    Only the suggested models (the free shortlist and those the stages run now) and any already allowed
    are numbered, so an account that serves hundreds of models is not printed in full; ``list`` prints
    them all, and any model the accounts serve may be named. Enter keeps the ones marked ``*``. A list
    that holds every model is saved as no list, so a model the accounts add later is offered too.
    """
    rows = current["models"]["options"]
    if len(rows) < 2:
        return current
    shown = [row for row in rows if row["ticked"] or row["suggested"]] or rows
    by_model = {row["model"]: row for row in rows}
    out(f"Which models may AutoCode use on {current['label']}? Your accounts serve {len(rows)}.")
    out("  Stages, measuring, automatic choices and fallbacks use only these; list them in the order you prefer.")
    for number, row in enumerate(shown, 1):
        out(f"  {number}) {'*' if row['ticked'] else ' '} {row['model']}{_facts(row)}")
    if len(shown) < len(rows):
        out(f"  {len(rows) - len(shown)} more are not suggested; type `list` to see them, or name any of them.")
    while True:
        answer = ask("  Models [Enter keeps the ones marked *; numbers or names; `all` for every model]: ").strip()
        if answer == "list":
            for row in rows:
                out(f"    {row['model']}{_facts(row)}" + (f"  ({row['reason']})" if row.get("reason") else ""))
            continue
        if answer.lower() == "all":
            picked = None
        elif not answer:
            picked = [row["model"] for row in shown if row["ticked"]]
        else:
            picked, unknown = [], []
            for word in answer.replace(",", " ").split():
                model = shown[int(word) - 1]["model"] if word.isdigit() and 0 < int(word) <= len(shown) else word
                if model not in by_model:
                    unknown.append(word)
                elif model not in picked:
                    picked.append(model)
            if unknown:
                out(f"  Not a number from 1 to {len(shown)} or a model your accounts serve: {', '.join(unknown)}")
                continue
        if picked == []:
            out("  Name at least one model.")
            continue
        if picked is not None and set(picked) == set(by_model):
            picked = None
        if picked is None and current["models"]["allowed"] is None:
            return current  # every model stays available, as it was
        try:
            return stage_choices.allow(backend, picked, workspace, file=file, resolve=resolve, discover=discover)
        except ValueError as error:
            out(f"  {error}")


def _keep(stage, free):
    by_model = {option["model"]: option for option in free}
    for route in (stage["chosen"], stage["default"]):
        if route and route.get("model") in by_model:
            option = by_model[route["model"]]
            effort = route.get("effort") or stage_choices.OWN_DEFAULT
            choices = stage_choices.effort_choices(option)
            return option, effort if effort in choices else _nearest(stage, option)
    return free[0], _nearest(stage, free[0])


def _nearest(stage, option) -> str:
    """The level the stage's default names, moved to one the option takes."""
    choices = stage_choices.effort_choices(option)
    wanted = stage["default"].get("effort") or "medium"
    return route_fit.nearest(wanted, [level for level in choices if level != stage_choices.OWN_DEFAULT]) or choices[0]


def _facts(option) -> str:
    facts = [option["family"]] if option.get("family") else []
    if option.get("context"):
        facts.append(f"{option['context'] // 1000}k context")
    if option.get("account"):
        facts.append(option["account"] + (f", {option['billing']}" if option.get("billing") else ""))
    return f" ({'; '.join(facts)})" if facts else ""


def _ask_model(stage, rows, keep, *, ask, out) -> str:
    keep_number = next(number for number, (option, _why) in enumerate(rows, 1) if option is keep)
    while True:
        answer = ask(f"  {stage['label']} model [{keep_number}]: ").strip()
        if not answer:
            return keep["model"]
        found = [
            (option, why) for number, (option, why) in enumerate(rows, 1) if answer in (str(number), option["model"])
        ]
        if not found:
            out(f"  Type a number from 1 to {len(rows)}.")
            continue
        option, why = found[0]
        if why:
            out(f"  {option['model']} is not available here: {why}.")
            continue
        return option["model"]


def _ask_effort(option, default, *, ask, out) -> str:
    choices = stage_choices.effort_choices(option)
    if choices == [stage_choices.OWN_DEFAULT]:
        out(f"  {option['model']} lists no reasoning levels; it runs at its own default.")
        return stage_choices.OWN_DEFAULT
    while True:
        answer = ask(f"  Reasoning level ({', '.join(choices)}) [{default}]: ").strip().lower()
        if not answer:
            return default
        if answer in choices:
            return answer
        out(f"  {option['model']} takes {', '.join(choices)}.")


def _terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


_ENGINES = ("opencode", "codex", "claude", "agy", "gemini")


def _dest_role(key: str, suffix: str) -> str:
    """Canonical destination key (e.g. ``builder`` or ``builder_strong``) for a model or effort flag."""
    canonical = names.flag("--" + key).removeprefix("--")
    return canonical.removesuffix(suffix).replace("-", "_")


_ROLE_MODEL_FLAGS = {f"--{key}": _dest_role(key, "-model") for key in project_config.MODELS if key != "single-model"}
_ROLE_EFFORT_FLAGS = {
    f"--{key}": _dest_role(key, "-reasoning-effort") for key in project_config.EFFORTS if key != "reasoning-effort"
}


def _checked_model(value: object, label: str) -> str:
    if not isinstance(value, str) or not stage_choices._MODEL.fullmatch(value):
        raise ValueError(f"{label} is not a valid model name: {value!r}")
    return value


def _checked_effort(value: object, label: str, *, role=False) -> str:
    valid = value in route_fit.VARIANT_CHOICES if role else value in route_fit.SCALE
    if not isinstance(value, str) or not valid:
        raise ValueError(f"{label} must be one of {', '.join(route_fit.SCALE)}")
    return value


def _parse_run_options(run_options: list[str]) -> tuple[dict, str | None, str | None]:
    """Read new-run model, effort and backend options supplied after ``--`` on ``stages list``."""
    models: dict[str, str] = {}
    efforts: dict[str, str] = {}
    single_model: str | None = None
    shared_effort: str | None = None
    engine: str | None = None
    provider: str | None = None
    has_role_model = False
    index = 0
    while index < len(run_options):
        token = run_options[index]
        if not token.startswith("--"):
            raise ValueError(f"unexpected argument after --: {token}")
        if "=" in token:
            flag, value = token.split("=", 1)
        else:
            flag = token
            if index + 1 >= len(run_options) or run_options[index + 1].startswith("-"):
                raise ValueError(f"{flag} needs a value")
            value = run_options[index + 1]
            index += 1
        index += 1
        if flag == "--single-model":
            single_model = _checked_model(value, flag)
        elif flag == "--reasoning-effort":
            shared_effort = _checked_effort(value, flag)
        elif flag == "--engine":
            if value not in _ENGINES:
                raise ValueError(f"--engine must be one of {', '.join(_ENGINES)}")
            engine = value
        elif flag == "--provider":
            if not value or value.startswith("-"):
                raise ValueError(f"--provider is not valid: {value!r}")
            provider = value
        elif flag in _ROLE_MODEL_FLAGS:
            has_role_model = True
            role = _ROLE_MODEL_FLAGS[flag]
            checked = _checked_model(value, flag)
            if role in stage_choices.ORDER:
                models[role] = checked
        elif flag in _ROLE_EFFORT_FLAGS:
            role = _ROLE_EFFORT_FLAGS[flag]
            checked = _checked_effort(value, flag, role=True)
            if role in stage_choices.ORDER:
                efforts[role] = checked
        else:
            raise ValueError(f"unsupported new-run option after --: {flag}")
    if single_model and has_role_model:
        raise ValueError("--single-model cannot be combined with per-role model flags")
    if provider == "codex":
        raise ValueError("codex is an engine, not a provider config: run with --engine codex")
    if engine in ("claude", "agy", "gemini") and provider not in (None, engine):
        raise ValueError(f"engine {engine} runs the built-in {engine} provider; it cannot run --provider {provider}")
    return (
        {
            "single_model": single_model,
            "has_role_model": has_role_model,
            "models": models,
            "efforts": efforts,
            "shared_effort": shared_effort,
        },
        engine,
        provider,
    )


def _configured(workspace, run_options: list[str]) -> tuple[dict | None, str | None, str | None]:
    """Merge project config (``project``) and trailing new-run options (``settings``) for ``chat_view``."""
    opt, engine, provider = _parse_run_options(run_options)
    project = project_config.read(workspace)
    proj_single: tuple[str, str] | None = None
    proj_has_role_model = False
    proj_models: dict[str, str] = {}
    proj_efforts: dict[str, str] = {}
    proj_shared_effort: str | None = None
    for key, (value, source) in project.items():
        flag = f"--{key}"
        if key == "single-model":
            proj_single = (_checked_model(value, f"{source}: {key}"), source)
        elif key == "reasoning-effort":
            proj_shared_effort = _checked_effort(value, f"{source}: {key}")
        elif flag in _ROLE_MODEL_FLAGS:
            proj_has_role_model = True
            role = _ROLE_MODEL_FLAGS[flag]
            checked = _checked_model(value, f"{source}: {key}")
            if role in stage_choices.ORDER:
                proj_models[role] = checked
        elif flag in _ROLE_EFFORT_FLAGS:
            role = _ROLE_EFFORT_FLAGS[flag]
            checked = _checked_effort(value, f"{source}: {key}", role=True)
            if role in stage_choices.ORDER:
                proj_efforts[role] = checked
    if proj_single and proj_has_role_model:
        raise ValueError(f"{proj_single[1]}: single-model cannot be combined with per-role model settings")
    single_model = (
        (opt["single_model"], "settings")
        if opt["single_model"]
        else ((proj_single[0], "project") if proj_single and not opt["has_role_model"] else None)
    )
    models = {} if opt["single_model"] else {role: (model, "project") for role, model in proj_models.items()}
    models.update({role: (model, "settings") for role, model in opt["models"].items()})
    efforts = {role: (effort, "project") for role, effort in proj_efforts.items()}
    efforts.update({role: (effort, "settings") for role, effort in opt["efforts"].items()})
    shared_effort = (
        (opt["shared_effort"], "settings")
        if opt["shared_effort"]
        else ((proj_shared_effort, "project") if proj_shared_effort else None)
    )
    tail = ["--", *run_options] if run_options else []
    configured = (
        {
            "single_model": single_model,
            "models": models,
            "efforts": efforts,
            "shared_effort": shared_effort,
            "tail": tail,
        }
        if (single_model or models or efforts or shared_effort or tail)
        else None
    )
    return configured, engine, provider


def _auto(value, *, as_json=False) -> int:
    """Show or set the measured-suggestion switch (autocode_route_suggestion): shadow records, off records nothing."""
    folder = providers.user_config_path().parent
    if value is not None:
        try:
            route_suggestion.save_mode(folder, value)
        except ValueError as error:
            print(f"autocode stages auto: {error}", file=sys.stderr)
            return 2
    current = route_suggestion.mode(folder)
    if as_json:
        print(json.dumps({"mode": current, "modes": list(route_suggestion.MODES)}))
    elif current == route_suggestion.OFF:
        print("Measured suggestions are off: new runs record none.")
    else:
        print(
            "Measured suggestions are in shadow: each new run records what the scoreboard would suggest for its "
            "stages beside the routes it runs, and changes none. `autocode stages auto off` turns them off."
        )
    return 0


def _stage(name):
    return ALIASES.get(name.replace("_", "-"), name) if name else None


def cli(argv=None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    cut = raw.index("--") if "--" in raw else None
    head, run_options = (raw[:cut], raw[cut + 1 :]) if cut is not None else (raw, [])
    args = parser().parse_args(head)
    if args.action == "auto":
        return _auto(args.stage, as_json=args.json)
    stage = _stage(args.stage)
    if run_options and (args.run_dir is not None or args.action != "list"):
        print(
            "autocode stages: new-run options after -- only list a new chat's stages; nothing is saved",
            file=sys.stderr,
        )
        return 2
    with env_prep.reuse_workspace_checks(getattr(args, "workspace", "."), getattr(args, "run_dir", None)):
        if args.run_dir is not None:
            return _run(args)
        if args.chat_stage and args.action != "list":
            print(
                f"autocode stages: {stage_choices.CHAT_FLAG} only lists a new chat's stages; it saves nothing",
                file=sys.stderr,
            )
            return 2
        if (args.allow or args.allow_all) and args.action != "models":
            print("autocode stages: --allow and --allow-all change `autocode stages models`", file=sys.stderr)
            return 2
        if args.stage_pick and args.action != "set":
            print(f"autocode stages: {SET_FLAG} names a stage for `autocode stages set`", file=sys.stderr)
            return 2
        try:
            if args.action == "choose":
                backend = args.backend or current_backend(args.workspace)
                if args.json or not _terminal():
                    print(
                        "autocode stages choose asks in a terminal; use `autocode stages set` elsewhere",
                        file=sys.stderr,
                    )
                    return 2
                try:
                    return 0 if choose(backend, args.workspace) else 1
                except (KeyboardInterrupt, EOFError):
                    print("\nNothing was saved.")
                    return 130
            if args.action == "set":
                backend = args.backend or current_backend(args.workspace)
                named = stage or args.model or args.effort
                if (named and not (stage and args.model and args.effort)) or not (named or args.stage_pick):
                    print(
                        f"autocode stages set needs a stage, --model and --effort, or {SET_FLAG} STAGE MODEL EFFORT",
                        file=sys.stderr,
                    )
                    return 2
                picks = _picks(args.stage_pick, SET_FLAG)
                if stage:
                    if stage in picks:
                        raise ValueError(f"autocode stages set names {stage} twice")
                    picks = {stage: (args.model, args.effort), **picks}
                try:
                    current = stage_choices.choose(backend, picks, args.workspace)
                except stage_choices.CrossCheckError as error:
                    # One stage at a time can never reach a table where checker and producer both move (#3312).
                    raise ValueError(
                        f"{error}. To change stages together, name each in one command: "
                        f"autocode stages set {SET_FLAG} STAGE MODEL EFFORT {SET_FLAG} STAGE MODEL EFFORT"
                    ) from error
            elif args.action == "models":
                backend = args.backend or current_backend(args.workspace)
                if args.allow and args.allow_all:
                    print("autocode stages models takes --allow MODEL or --allow-all, not both", file=sys.stderr)
                    return 2
                if args.allow or args.allow_all:
                    current = stage_choices.allow(backend, None if args.allow_all else args.allow, args.workspace)
                else:
                    current = stage_choices.view(backend, args.workspace)
                if not args.json:
                    print(models_text(current))
                    return 0
            elif args.action == "reset":
                backend = args.backend or current_backend(args.workspace)
                current = stage_choices.reset(backend, stage, args.workspace)
            else:
                configured, run_engine, run_provider = _configured(args.workspace, run_options)
                if args.backend:
                    backend = args.backend
                elif run_provider:
                    backend = run_provider
                elif run_engine in ("claude", "agy", "gemini"):
                    backend = run_engine
                elif run_engine in ("codex", "opencode"):
                    backend = run_engine if run_engine == "codex" else _default_backend()
                else:
                    backend = current_backend(args.workspace)
                current = stage_choices.chat_view(
                    backend,
                    _picks(args.chat_stage, stage_choices.CHAT_FLAG),
                    _list_command(args),
                    args.workspace,
                    configured=configured,
                )
        except ValueError as error:
            print(f"autocode stages: {error}", file=sys.stderr)
            return 2
    print(json.dumps(current) if args.json else text(current))
    return 0


def _picks(given, flag) -> dict:
    """``{role: (model, effort)}`` from each ``FLAG STAGE MODEL EFFORT``; a stage named twice is refused."""
    picks: dict = {}
    for name, model, effort in given or ():
        role = _stage(name)
        if role in picks:
            raise ValueError(f"{flag} names {role} twice")
        picks[role] = (model, effort)
    return picks


def _list_command(args) -> list[str]:
    """This list's own arguments without the chat's picks, which ``chat_view`` adds to each command it names."""
    words = ["stages", "list", "--json"]
    if args.backend:
        words += ["--backend", args.backend]
    if args.workspace != ".":
        words += ["--workspace", args.workspace]
    return words


def _run(args) -> int:
    """``list --run-dir RUN``: the run's own stages (autocode_run_stage_models.view); read-only."""
    if args.action != "list" or args.backend or args.chat_stage:
        print(
            "autocode stages --run-dir only lists a run's stages; change one with the `set` command it names",
            file=sys.stderr,
        )
        return 2
    run_dir = Path(args.run_dir)
    try:
        state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            raise ValueError("its state.json is not a saved run")
        workspace = state.get("workspace") or args.workspace
        current = run_stage_models.view(cast("RunState", state), run_dir, workspace)
    except (OSError, ValueError) as error:
        print(f"autocode stages: {args.run_dir} cannot be read: {error}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(current))
        return 0
    lines = [f"Stages of this run on {current['label']}:"]
    lines += [
        f"  {row['label']}: {row['chosen']['model']} at {row['chosen']['effort'] or 'its own default level'}"
        for row in current["stages"]
    ]
    lines.append(current["reason"] or "Change one with: autocode --run-dir RUN --stage-model STAGE MODEL EFFORT")
    print("\n".join(lines))
    return 0
