"""The model and reasoning level each stage runs, chosen by the person once and kept for every new task.

Owner decision 2026-10-30: at setup AutoCode asks which model and reasoning level each stage of a
task runs, says what the stage does and what kind of model and level suits it, and remembers the
answer. The person can change it at any time (``autocode stages``); every new task reads it before
it begins, and a task already running keeps the routes it started with.

The choices live in one file AutoCode writes, ``~/.config/autocode/stages.toml``, with one table per
backend, because a Claude model name means nothing to Codex::

    [claude]
    builder = { model = "claude-haiku-4-5-20251001", effort = "medium" }

A saved choice acts as the person typing that stage's ``--ROLE-model`` and
``--ROLE-reasoning-effort`` flags, so every check a typed flag gets still applies. A flag on the
command line and the project's own ``.autocode/config.toml`` win over it; ``--single-model`` leaves
every saved choice out of the run, and a shared ``--reasoning-effort`` leaves out the saved levels.
One difference from a typed level (owner decision 2026-11-05): a saved level is a ceiling for the
three review stages, which run one level below it on a small, clear task (autocode_review_effort).

The person may also say which models AutoCode may use on a backend at all (``[allowed]`` in the same
file, ``autocode_allowed_models``): ``offers`` then lists only those, so every stage list, measurement,
automatic choice and fallback stays inside them.

``offers`` lists what a stage may run on: for OpenCode and Kilo the models their connected accounts
serve, from the tools' own local listings (``autocode_route_discovery``), with the reasoning levels
and family each listing declares; for Claude Code and Codex the models AutoCode runs on them. A
model whose listing says it cannot call tools is left out, because every stage works through tools.
No price is read. An option that would let a checker run the model whose work it checks is marked
``unavailable`` with the reason, and ``choose`` refuses it, as a run's dispatch check would.

Layer: runtime helper over the provider facades and route discovery. It imports nothing from the
CLI, the controller or run configuration; ``autocode_stages_cli`` is its interface.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import tomllib
import types
from pathlib import Path

try:
    from . import autocode_allowed_models as allowed_models
    from . import autocode_captured_process as captured
    from . import autocode_model_identity as model_identity
    from . import autocode_model_shortlist as model_shortlist
    from . import autocode_names as names
    from . import autocode_project_config as project_config
    from . import autocode_providers as providers
    from . import autocode_roles as roles
    from . import autocode_route_backend as route_backend
    from . import autocode_route_discovery as route_discovery
    from . import autocode_route_fit as route_fit
    from . import autocode_stage_backend as stage_backend
    from . import autocode_stage_probe as stage_probe
    from . import autocode_util as util
    from . import autocode_verifier_independence as independence
except ImportError:
    import autocode_allowed_models as allowed_models
    import autocode_captured_process as captured
    import autocode_model_identity as model_identity
    import autocode_model_shortlist as model_shortlist
    import autocode_names as names
    import autocode_project_config as project_config
    import autocode_providers as providers
    import autocode_roles as roles
    import autocode_route_backend as route_backend
    import autocode_route_discovery as route_discovery
    import autocode_route_fit as route_fit
    import autocode_stage_backend as stage_backend
    import autocode_stage_probe as stage_probe
    import autocode_util as util
    import autocode_verifier_independence as independence

# Non-Codex engines apply --reasoning-effort to the execution roles that copy task_planner's defaults.
_SHARED_EFFORT_ROLES = frozenset({"task_planner", "builder", "tester", "completion"})

# The stages a person chooses for, in the order a task runs them: (role, job, what it does, advice).
# The role is the run's route name, so its flags are --ROLE-model and --ROLE-reasoning-effort; the job
# is its screen name in autocode_roles. The Resolver's route starts as a copy of astra (docs/models.md), and
# the workflow jobs copy theirs from the stage that names them (autocode_role_transport.DERIVED_ROLES).
STAGES = (
    (
        "requirements",
        "requirements",
        "Turns your idea into requirements: reads the repository and asks you only about real ambiguity. "
        "It writes no code.",
        "A capable all-round model at medium. Clear questions matter more than deep reasoning here, "
        "and it runs once per task.",
    ),
    (
        "planner",
        "planner",
        "Drafts the plan: the tasks, their order and the test that proves each one, then revises it after review.",
        "A capable model at high. A sound plan saves Builder rounds, and it runs only a few times per task.",
    ),
    (
        "plan_reviewer",
        "plan_reviewer",
        "Challenges the plan before you see it and makes the final planning call. Its model also runs the "
        "Investigator that finds why a stage got stuck, and the Design Reviewer.",
        "Your strongest judge at high. It never runs the Planner's model, so it catches what the Planner missed.",
    ),
    (
        "builder",
        "builder",
        "Writes the code for one task; several Builders run in parallel.",
        "A fast, cheaper model at medium. It makes the most calls, and the Tester checks everything it "
        "writes; a stuck Builder gets one stronger attempt on its own.",
    ),
    (
        "tester",
        "tester",
        "Checks each Builder's work in a separate session and proves its new tests fail without the change. "
        "Its model also writes the acceptance tests.",
        "A strong model at high, never the Builder's. A bug caught here costs less than one caught at completion.",
    ),
    (
        "completion",
        "completion",
        "Decides whether the whole task is done or sends it back for more work.",
        "A strong judge at medium, never the Builder's model. It weighs evidence rather than writing code, "
        "so medium is usually enough.",
    ),
    (
        "task_planner",
        "resolver",
        "Steps in when a stage stops making progress, and plans the steps inside each task.",
        "Your strongest model at high, since it gets the hardest problems. It is not cheap: on large builds "
        "it ran one to five times a run, mostly when a stage kept failing the same way, and those calls were "
        "about a fifth of the spend. To save there, pick a strong but cheaper model.",
    ),
)
ORDER = tuple(stage[0] for stage in STAGES)
LABELS = {
    role: (roles.ROUTE_SCREEN["task_planner"] if role == "task_planner" else roles.SCREEN[job])
    for role, job, _does, _advice in STAGES
}
BACKEND_LABELS = stage_backend.LABELS
# Codex has no model listing. These are the bare GPT names AutoCode runs on it (autocode_configure
# DEFAULT_ROLE_MODELS, whose joint planning copies the task_planner route into Requirements and the Planner
# and gives the Plan Reviewer CODEX_PLAN_REVIEWER_MODELS[0]; tests keep them in step).
CODEX_MODELS = route_discovery.CODEX_MODELS
CODEX_DEFAULTS = {role: "gpt-5.6-sol" for role in ORDER} | {"builder": "gpt-5.6-terra", "plan_reviewer": "gpt-6-astra"}
# The level a model with no reasoning variants takes: its own default, sent as no level at all.
OWN_DEFAULT = "default"
# A new chat's pick for itself alone (chat_view): ``autocode stages list --chat-stage ROLE MODEL EFFORT``.
CHAT_FLAG = "--chat-stage"
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+/-]{0,199}$")
_BACKEND = re.compile(r"[a-z][a-z0-9_]{0,62}$")
HEADER = (
    "# The model and reasoning level each stage of a new task runs, per backend.\n"
    "# Written by `autocode stages` and `autocode setup`; change them there. A flag on the command line\n"
    "# or the project's .autocode/config.toml still wins for that run.\n"
)


def path() -> Path:
    """``stages.toml`` beside the user's ``config.toml`` (``$XDG_CONFIG_HOME/autocode``)."""
    return providers.user_config_path().with_name("stages.toml")


def load(file=None) -> dict:
    """The saved choices, ``{backend: {role: {"model", "effort"}}}``; empty when nothing is saved.

    Raises ValueError, naming the file, for a file that is not TOML or names a stage, model or level
    no flag would take, so a run never silently runs models the person did not choose.
    """
    file = Path(file) if file is not None else path()
    table = _table(file)
    found: dict = {}
    for backend, stages in table.items():
        if backend == allowed_models.TABLE:
            continue  # the models AutoCode may use (allowed), read by ``allowed``
        if not isinstance(stages, dict) or not _BACKEND.fullmatch(str(backend)):
            raise ValueError(f"{file}: [{backend}] must be a table of stages")
        for written, choice in stages.items():
            # A stage saved under its old name (``glm = …``) is read as its renamed route (``planner``).
            role = names.current_route(written)
            if role in found.get(backend, {}):
                raise ValueError(f"{file}: [{backend}] names {role} twice; keep one of {written} and {role}")
            if role not in ORDER:
                raise ValueError(f"{file}: [{backend}] {role} is not a stage; the stages are {', '.join(ORDER)}")
            model = choice.get("model") if isinstance(choice, dict) else None
            effort = choice.get("effort") if isinstance(choice, dict) else None
            if not isinstance(model, str) or not _MODEL.fullmatch(model):
                raise ValueError(f"{file}: [{backend}] {role} needs a model name")
            if effort is not None and not route_fit.valid_variant(effort):
                raise ValueError(f"{file}: [{backend}] {role} effort must be a valid reasoning variant")
            found.setdefault(backend, {})[role] = {"model": model, "effort": effort}
    return found


def _table(file: Path) -> dict:
    if not file.is_file():
        return {}
    try:
        return tomllib.loads(file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as error:
        raise ValueError(f"{file} cannot be read as TOML: {error}; fix it or run `autocode stages reset`") from error


def allowed(backend, file=None) -> tuple[str, ...] | None:
    """The models the person allows AutoCode to use on ``backend``, in their order; None for every model.

    Raises ValueError, naming the file, for a list no model name fits, as ``load`` does.
    """
    file = Path(file) if file is not None else path()
    return allowed_models.read(_table(file).get(allowed_models.TABLE), file).get(backend)


_KEEP = object()


def save(choices: dict, file=None, *, allowed=_KEEP) -> Path:
    """Write every backend's choices at once, replacing the file atomically.

    ``allowed`` (``{backend: (model, ...)}``) replaces the models AutoCode may use; by default the
    file's own list is kept, or none when the file cannot be read.
    """
    file = Path(file) if file is not None else path()
    if allowed is _KEEP:
        try:
            allowed = allowed_models.read(_table(file).get(allowed_models.TABLE), file)
        except ValueError:
            allowed = {}
    lines = [HEADER, *allowed_models.lines(allowed)]
    for backend in sorted(choices):
        stages = choices[backend]
        lines.append(f"[{backend}]")
        for role in ORDER:
            if role in stages:
                choice = stages[role]
                fields = [f"model = {json.dumps(choice['model'])}"]
                if choice.get("effort"):
                    fields.append(f"effort = {json.dumps(choice['effort'])}")
                lines.append(f"{role} = {{ {', '.join(fields)} }}")
        lines.append("")
    file.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=file.parent, prefix=".stages-", suffix=".toml")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write("\n".join(lines))
        os.replace(temporary, file)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return file


def offers(backend, workspace=None, *, resolve=None, discover=None, file=None, every=False, facade=False) -> list[dict]:
    """The models a stage on ``backend`` may run, each with the levels it takes and its family.

    Only the models the person allows AutoCode to use (``allowed``), unless ``every``: then every model
    the backend's accounts serve, which is what a person picks that list from. ``facade`` lists the tool as
    a stage bound to it runs it, through its provider config (the bundled ``codex`` config reads Codex's
    own catalog), not as the Codex engine's fixed list.
    ``levels_listed`` says whether the levels come from the tool's own listing; otherwise they are
    AutoCode's scale and the tool's own check decides at launch. Raises RuntimeError or ValueError when
    the tool cannot list what its accounts serve, so a person is never offered a guess.
    """
    listed = _offers(backend, workspace, resolve=resolve, discover=discover, facade=facade)
    return listed if every else allowed_models.keep(listed, allowed(backend, file))


def _offers(backend, workspace, *, resolve, discover, facade=False) -> list[dict]:
    if backend == "codex" and not facade:
        return [_option(model, None, account="ChatGPT (Codex login)", billing="subscription") for model in CODEX_MODELS]
    provider = (resolve or providers.resolve)(backend)
    auth_table = getattr(provider, "auth_table", None)
    if callable(auth_table):
        table = auth_table()
        if not table.get("command") and not table.get("routes"):
            # A configured command provider without an account-routing contract can still expose
            # the models its own config or models command declares. The provider itself validates
            # that list again before launch; no billing/account claim is inferred here.
            listed = provider.available_models(workspace)
            if listed is None:
                raise RuntimeError(f"{BACKEND_LABELS.get(backend, backend)} cannot list its models")
            return [_option(model, None) for model in sorted(listed)]
        found = (discover or route_discovery.discover)(provider, workspace)
        rows = []
        for candidate in found["candidates"]:
            facts = candidate.get("metadata") or {}
            if facts.get("toolcall") is False:
                continue
            rows.append(
                _option(
                    candidate["model"],
                    candidate.get("levels"),
                    account=candidate.get("account"),
                    billing=candidate.get("billing"),
                    facts=facts,
                )
            )
        return rows
    if callable(getattr(provider, "auth_logins", None)):
        found = (discover or route_discovery.discover)(provider, workspace)
        rows = []
        for candidate in found["candidates"]:
            facts = candidate.get("metadata") or {}
            if facts.get("toolcall") is False:
                continue
            rows.append(
                _option(
                    candidate["model"],
                    candidate.get("levels"),
                    account=candidate.get("account"),
                    billing=candidate.get("billing"),
                    facts=facts,
                )
            )
        return rows
    per_model = getattr(provider, "model_levels", None)
    if callable(per_model):
        listed_levels = per_model(workspace)
        if not listed_levels:
            raise RuntimeError(f"{BACKEND_LABELS.get(backend, backend)} cannot list its models")
        billing = "subscription" if backend in ("claude", "gemini", "agy") else None
        account = {
            "claude": "Claude subscription",
            "gemini": "Google sign-in",
            "agy": "Antigravity sign-in",
        }.get(backend)
        return [
            _option(model, list(listed_levels[model]), account=account, billing=billing)
            for model in sorted(listed_levels)
        ]
    listed = provider.available_models(workspace)
    if listed is None:
        raise RuntimeError(f"{BACKEND_LABELS.get(backend, backend)} cannot list its models")
    billing = "subscription" if backend in ("claude", "gemini", "agy") else None
    account = {
        "claude": "Claude subscription",
        "gemini": "Google sign-in",
        "agy": "Antigravity sign-in",
    }.get(backend)
    # Gemini CLI takes no reasoning level, so its models offer only their own default.
    levels: list[str] | None = [] if backend == "gemini" else None
    return [_option(model, levels, account=account, billing=billing) for model in sorted(listed)]


def _option(model, levels, *, account=None, billing=None, facts=None) -> dict:
    facts = facts or {}
    return {
        "model": model,
        "levels": list(route_fit.SCALE) if levels is None else list(levels),
        "levels_listed": levels is not None,
        "family": facts.get("family") or model_identity.family(model) or None,
        "context": facts.get("context"),
        "account": account,
        "billing": billing,
        # What the free shortlist reads (autocode_model_shortlist): None where the listing says nothing.
        "reasoning": facts.get("reasoning"),
        "release_date": facts.get("release_date"),
    }


def defaults(backend, *, resolve=None) -> dict:
    """``{role: {"model", "effort"}}``: what a stage runs on ``backend`` when nobody chose."""
    if backend == "codex":
        # A Codex run takes the level in the person's own Codex config; None says so.
        return {role: {"model": CODEX_DEFAULTS[role], "effort": None} for role in ORDER}
    provider = (resolve or providers.resolve)(backend)
    models = getattr(provider, "DEFAULT_MODELS", None) or {}
    efforts = getattr(provider, "DEFAULT_REASONING_EFFORTS", None) or {}
    found = {}
    for role in ORDER:
        model = models.get(role) or (models.get("planner") if role == "requirements" else None)
        found[role] = {"model": model, "effort": efforts.get(role)}
    return found


def effort_choices(option) -> list[str]:
    """The levels a person may pick for ``option``, lowest first, or its own default when it lists none.

    Standard levels have a known order; other provider-declared variants retain their listing order.
    """
    levels = [level for level in option["levels"] if route_fit.valid_variant(level)]
    return (
        [level for level in route_fit.SCALE if level in levels]
        + list(dict.fromkeys(level for level in levels if level not in route_fit.SCALE))
    ) or [OWN_DEFAULT]


class CrossCheckError(ValueError):
    """A pick refused because a stage would share a model with a stage it checks, or that checks it."""


def unavailable(role, model, effective, *, backend, backends=None) -> str | None:
    """Why ``role`` may not run ``model`` beside the other stages' models, or None.

    ``effective`` maps each other role to the model it will run (a choice, or a default the backend
    offers). A checker never runs the model whose work it checks (autocode_verifier_independence);
    on Claude Code, Codex and Gemini CLI, which reach one vendor, two different models of that vendor may.
    """
    vendor = backend in ("claude", "codex", "gemini", "agy")
    checkers = []
    for producer, verifier, _label in independence.PAIRS:
        other_role = producer if role == verifier else verifier
        other = effective.get(other_role)
        pair_vendor = vendor and (backends is None or backends.get(other_role) == backend)
        if role == verifier and other and independence.shares(other, model, vendor_engine=pair_vendor):
            return (
                f"the {LABELS[verifier]} checks the {LABELS[producer]}'s work, and the {LABELS[producer]} runs {other}"
            )
        if role == producer and other and independence.shares(model, other, vendor_engine=pair_vendor):
            checkers.append((LABELS[verifier], other))
    if len(checkers) == 1:
        ((label, other),) = checkers
        return f"the {label} checks this stage's work and runs {other}; change the {label} too"
    if checkers:
        # Every checker that clashes is named, so changing the one named first does not leave another.
        runs = {other for _label, other in checkers}
        if len(runs) == 1:
            first, second = (label for label, _other in checkers)
            return f"the {first} and the {second} check this stage's work and run {runs.pop()}; change both too"
        named = " and ".join(f"the {label} (runs {other})" for label, other in checkers)
        return f"{named} check this stage's work; change both too"
    return None


def view(backend, workspace=None, *, file=None, resolve=None, discover=None) -> dict:
    """The stage list a client renders as one dropdown per stage, and the commands that change it.

    Each stage names what it does, advice on the model and level that suit it, the default, the saved
    choice (or None), its options and two argument arrays following ``autocode``: ``set.next_command``,
    whose ``MODEL`` a client fills with one of ``options[].model`` and ``EFFORT`` with one of that
    option's ``effort_choices``, refusing anything else, and ``reset.next_command`` while a choice is
    saved. ``options_stop`` says why no options could be listed.
    """
    found = _read(backend, workspace, file, resolve, discover)
    return _build(backend, *found[:5], probe=True, models=found[5])


def _build(backend, file, saved, fallback, options, stop, effective=None, *, probe=False, models=None) -> dict:
    """``view`` from what ``_read`` found; ``effective`` (each role's model) defaults to the saved choices'.

    With ``probe``, each stage that has a probe also gets its measure-and-approve offer
    (``autocode_stage_probe``), pinning the routes this list shows for the other stages.
    """
    if effective is None:
        effective = _effective(saved, fallback, options)
    stages = []
    defaults = {}
    for role, _job, does, advice in STAGES:
        rows = _rows(role, options, effective, backend)
        default = dict(fallback[role])
        offered = next((row for row in rows if row["model"] == default["model"]), None)
        if offered is not None and default["effort"] and offered["levels_listed"]:
            # An unsupported default fits a declared level or uses the model's own default.
            default["effort"] = route_fit.nearest(default["effort"], offered["levels"])
        defaults[role] = {**default, "offered": offered is not None}
        stages.append(
            {
                "id": role,
                "label": LABELS[role],
                "does": does,
                "advice": advice,
                "flag": f"--{role.replace('_', '-')}-model",
                "effort_flag": f"--{role.replace('_', '-')}-reasoning-effort",
                "default": {**default, "offered": offered is not None},
                "chosen": saved.get(role),
                "options": rows,
                "set": {"next_command": _command("set", role, backend) + ["--model", "MODEL", "--effort", "EFFORT"]},
                "reset": {"next_command": _command("reset", role, backend)} if role in saved else None,
            }
        )
    for stage in stages:
        stage["probe"] = None
    if probe:
        routes = {role: saved.get(role) or (defaults[role] if defaults[role]["offered"] else {}) for role in defaults}
        for stage in stages:
            stage["probe"] = stage_probe.offer(
                stage["id"],
                stage["options"],
                routes,
                backend=backend,
                default_effort=fallback[stage["id"]].get("effort"),
            )
    return {
        "version": 1,
        "backend": backend,
        "label": BACKEND_LABELS.get(backend, backend),
        "file": str(file),
        "options_stop": stop,
        "stages": stages,
        "models": None if models is None else _models_view(backend, models, saved, fallback),
    }


def _models_view(backend, models, saved, fallback) -> dict:
    """Which models AutoCode may use on ``backend`` and the command that changes that (``allow``).

    ``options`` is every model the accounts serve. ``suggested`` marks the free shortlist
    (autocode_model_shortlist) and every model a stage runs now, so taking the suggestion moves no stage;
    ``reason`` says why a model is or is not suggested. A client replaces the word ``MODELS`` in
    ``set.next_command`` with ``--allow MODEL`` for each model the person keeps, in their order.
    """
    every, chosen = models
    running = {route["model"] for route in saved.values()} | {
        fallback[role]["model"] for role in ORDER if fallback[role]["model"] and role not in saved
    }
    shortlist = {row["model"]: row for row in model_shortlist.shortlist([_candidate(option) for option in every])}
    options = []
    for option in every:
        row = shortlist.get(option["model"]) or {}
        runs = option["model"] in running
        options.append(
            {
                "model": option["model"],
                "family": option.get("family"),
                "account": option.get("account"),
                "billing": option.get("billing"),
                "suggested": bool(row.get("suggested")) or runs,
                # What a picker shows ticked: the saved list, or the suggestion while there is none.
                "ticked": (bool(row.get("suggested")) or runs) if chosen is None else option["model"] in chosen,
                "reason": "a stage runs it now" if runs and not row.get("suggested") else row.get("reason"),
            }
        )
    options.sort(key=lambda item: (not item["suggested"], item["model"]))
    base = ["stages", "models", "--backend", backend, "--json"]
    return {
        "allowed": None if chosen is None else list(chosen),
        "options": options,
        "set": {"next_command": [*base, "MODELS"]},
        "clear": {"next_command": [*base, "--allow-all"]} if chosen is not None else None,
    }


def _candidate(option) -> dict:
    """An option in the shape the shortlist reads (``autocode_route_discovery`` candidates)."""
    return {
        "model": option["model"],
        "billing": option.get("billing"),
        "levels": option.get("levels") if option.get("levels_listed") else None,
        "metadata": {
            "reasoning": option.get("reasoning"),
            "context": option.get("context"),
            "release_date": option.get("release_date"),
        },
    }


def run_view(
    backend,
    routes,
    set_command,
    workspace=None,
    *,
    resolve=None,
    discover=None,
    backends=None,
    others=(),
    facade_engine=False,
    facade_roles=None,
) -> dict:
    """The same stage list for one started run: ``routes`` (``{role: {"model", "effort"}}``) is what it runs.

    A started run keeps its own routes (autocode_run_stage_models changes them), so each stage's
    ``chosen`` and ``default`` are the run's current route, an option is ``unavailable`` against the
    run's other routes, and ``set.next_command`` is ``set_command(role)``, with the same ``MODEL`` and
    ``EFFORT`` placeholders. There is nothing to reset and no file: ``reset`` and ``file`` are null.
    ``backends`` maps each role to the tool it runs on now, shown as the stage's ``tool``.

    ``others`` (``[(tool, label, options, stop)]``) are other signed-in tools a stage may move to (#4445). On
    a run on the facade engine (``facade_engine``), each stage lists every listed tool's models, the tool it
    runs on now first, each option with ``tool`` naming its tool and ``model`` spelled as ``MODEL`` takes it:
    bare on the stage's own tool, ``TOOL:MODEL`` on any other. The view's ``tools`` lists ``others``, each
    with its ``stop`` when it could not list its models. A tool bound as a facade lists through its provider
    config (``offers(facade=True)``), the bundled ``codex`` config included.
    """
    backends = backends or {role: backend for role in routes}
    listings = {}
    stops = []
    # A run without saved routes still reports whether its backend's catalogue is available.
    for tool in dict.fromkeys(backends.values() or (backend,)):
        try:
            listings[tool] = offers(
                tool,
                workspace,
                resolve=resolve,
                discover=discover,
                facade=facade_engine and not (backend == "codex" and tool == "codex"),
            )
        except captured.ProcessError:
            raise
        except (RuntimeError, ValueError, OSError) as error:
            listings[tool] = []
            stops.append(f"{tool}: {error}")
    stop = "; ".join(stops) or None
    for tool, _label, listed, _why in others:
        listings.setdefault(tool, listed)
    effective = {role: route["model"] for role, route in routes.items()}
    stages = []
    for role, _job, does, advice in STAGES:
        if role not in routes:
            continue  # a run saved before this stage had its own route
        on = backends[role]
        tools = (
            [on, *(tool for tool in listings if tool != on)]
            if facade_engine and (facade_roles is None or role in facade_roles)
            else [on]
        )
        rows = []
        for tool in tools:
            # A model on the tool the stage runs on now is named bare; any other tool's as TOOL:MODEL.
            rows += [
                {**row, "model": row["model"] if tool == on else f"{tool}:{row['model']}", "tool": tool}
                for row in _rows(role, listings[tool], effective, tool, backends=backends)
            ]
        current = {"model": routes[role]["model"], "effort": routes[role].get("effort")}
        offered = {row["model"] for row in rows if row["tool"] == on}
        stages.append(
            {
                "id": role,
                "label": LABELS[role],
                "does": does,
                "advice": advice,
                "flag": f"--{role.replace('_', '-')}-model",
                "effort_flag": f"--{role.replace('_', '-')}-reasoning-effort",
                "default": {**current, "offered": current["model"] in offered},
                "chosen": current,
                "tool": on,
                "options": rows,
                "set": {"next_command": list(set_command(role))},
                "reset": None,
                "probe": None,  # a started run's models are changed, not measured (Stage models measures)
            }
        )
    return {
        "version": 1,
        "backend": backend,
        "label": BACKEND_LABELS.get(backend, backend),
        "file": None,
        "options_stop": stop,
        "stages": stages,
        "models": None,  # a started run keeps its routes; Stage models changes which models AutoCode may use
        "tools": [{"tool": tool, "label": label, "stop": why} for tool, label, _options, why in others],
    }


def _rows(role, options, effective, backend, *, backends=None) -> list[dict]:
    """``options`` for ``role``: each with the levels a person may pick and why it may not run, if so."""
    others = {other: model for other, model in effective.items() if other != role}
    return [
        {
            **option,
            "effort_choices": effort_choices(option),
            "unavailable": unavailable(role, option["model"], others, backend=backend, backends=backends),
        }
        for option in options
    ]


def _read(backend, workspace, file, resolve, discover):
    """``(file, saved, fallback, options, stop, (every, allowed))``: ``options`` are the allowed models,
    ``every`` all the backend's accounts serve and ``allowed`` the person's list, or None."""
    file = Path(file) if file is not None else path()
    saved = load(file).get(backend, {})
    chosen = allowed(backend, file)
    fallback = defaults(backend, resolve=resolve)
    try:
        every, stop = offers(backend, workspace, resolve=resolve, discover=discover, every=True), None
    except captured.ProcessError:
        raise
    except (RuntimeError, ValueError, OSError) as error:
        every, stop = [], str(error)
    options = allowed_models.keep(every, chosen)
    return file, saved, fallback, options, stop, (every, chosen)


def _command(action, role, backend):
    return ["stages", action, role, "--backend", backend, "--json"]


def _effective(saved, fallback, options) -> dict:
    """The model each role will run: the saved choice, else a default the backend offers.

    A default the backend does not offer is left out: automatic selection replaces it with an
    independent route, so it constrains nothing.
    """
    listed = {option["model"] for option in options}
    found = {}
    for role in ORDER:
        if role in saved:
            found[role] = saved[role]["model"]
        elif fallback[role]["model"] in listed:
            found[role] = fallback[role]["model"]
    return found


def choose(backend, picks, workspace=None, *, file=None, resolve=None, discover=None) -> dict:
    """Save ``picks`` (``{role: (model, effort)}``) on ``backend`` at once; return the updated view.

    Each pick is checked against the backend's own offer and against the other stages as they will
    stand once every pick is saved, so a Builder and a Tester can be changed together. Refuses
    (ValueError) a stage, model or level the view does not offer, or a model a stage's checker or
    producer runs; nothing is saved then. ``effort`` is one of the option's ``effort_choices``, and
    the model's own default is saved as no level.
    """
    for role in picks:
        if role not in ORDER:
            raise ValueError(f"{role} is not a stage; the stages are {', '.join(ORDER)}")
    file, saved, fallback, options, stop, (offered, _chosen) = _read(backend, workspace, file, resolve, discover)
    _check(backend, picks, saved, fallback, options, stop)
    # Discovery stays outside the lock, so a slow listing never holds up another save. Under it the
    # file is read again and the picks checked against what is saved now, so an update another window
    # saved meanwhile is kept and still constrains these picks (#3858).
    with util.store_lock(file):
        every = load(file)
        chosen = allowed(backend, file)
        options = allowed_models.keep(offered, chosen)
        _check(backend, picks, every.get(backend, {}), fallback, options, stop)
        for role, (model, effort) in picks.items():
            every.setdefault(backend, {})[role] = {"model": model, "effort": None if effort == OWN_DEFAULT else effort}
        save(every, file)
    # Returning a successful save must not depend on a second backend discovery.
    models = (offered, chosen)
    return _build(backend, file, every.get(backend, {}), fallback, options, stop, probe=True, models=models)


def _check(backend, picks, saved, fallback, options, stop) -> dict:
    """Refuse (ValueError) a pick the backend does not offer, a level its model does not take, or a model
    a checker or producer of the stage runs once every pick stands; return each role's model then."""
    label = BACKEND_LABELS.get(backend, backend)
    if stop and picks:
        raise ValueError(f"cannot list {label}'s models: {stop}")
    by_model = {option["model"]: option for option in options}
    after = {**saved, **{role: {"model": model, "effort": effort} for role, (model, effort) in picks.items()}}
    effective = _effective(after, fallback, options)
    for role, (model, effort) in picks.items():
        option = by_model.get(model)
        if option is None:
            raise ValueError(f"{label} does not offer {model} to your accounts; `autocode stages` lists them")
        others = {other: chosen for other, chosen in effective.items() if other != role}
        reason = unavailable(role, model, others, backend=backend)
        if reason:
            raise CrossCheckError(f"the {LABELS[role]} cannot run {model}: {reason}")
        if effort not in effort_choices(option):
            raise ValueError(f"{model} takes {', '.join(effort_choices(option))}, not {effort}")
    return effective


def _configured_routes(
    backend: str, configured: dict | None, saved: dict, fallback: dict, options: list[dict]
) -> dict[str, dict]:
    """Resolve explicit project/new-run model and effort overrides per stage without touching ``stages.toml``."""
    if not configured:
        return {}
    single = configured.get("single_model")
    models = configured.get("models") or {}
    efforts = configured.get("efforts") or {}
    shared_effort = configured.get("shared_effort")
    by_model = {option["model"]: option for option in options}

    def fit_effort(model: str, effort: str | None) -> str | None:
        offered = by_model.get(model)
        if offered is not None and offered["levels_listed"]:
            if not offered["levels"]:
                return None
            if effort:
                return route_fit.nearest(effort, offered["levels"])
        return effort

    def explicit_effort(role: str) -> tuple[str | None, str] | None:
        entry = efforts.get(role)
        if entry is not None:
            return (None if entry[0] == OWN_DEFAULT else entry[0], entry[1])
        if backend == "codex" and role in ("requirements", "planner", "plan_reviewer") and "task_planner" in efforts:
            entry = efforts["task_planner"]
            return (None if entry[0] == OWN_DEFAULT else entry[0], entry[1])
        if shared_effort is not None and (backend == "codex" or role in _SHARED_EFFORT_ROLES):
            return shared_effort
        return None

    resolved: dict[str, dict] = {}
    if single is not None:
        single_model, single_source = single
        for role in ORDER:
            eff_entry = explicit_effort(role)
            effort = eff_entry[0] if eff_entry is not None else fit_effort(single_model, fallback[role]["effort"])
            resolved[role] = {"model": single_model, "effort": effort, "source": single_source}
        return resolved

    for role in ORDER:
        model_entry = models.get(role)
        if model_entry is None and role not in saved:
            if role == "requirements" and "planner" in models:
                model_entry = models["planner"]
            elif backend == "codex" and role in ("requirements", "planner") and "task_planner" in models:
                model_entry = models["task_planner"]
        eff_entry = explicit_effort(role)
        if model_entry is not None:
            cfg_model, cfg_source = model_entry
            effort = eff_entry[0] if eff_entry is not None else fit_effort(cfg_model, fallback[role]["effort"])
            resolved[role] = {"model": cfg_model, "effort": effort, "source": cfg_source}
            continue
        base_model = (
            saved[role]["model"]
            if role in saved
            else (fallback[role]["model"] if fallback[role]["model"] in by_model else None)
        )
        if base_model is None:
            continue
        if eff_entry is not None:
            resolved[role] = {"model": base_model, "effort": eff_entry[0], "source": eff_entry[1]}
        elif shared_effort is not None and role in saved and saved[role].get("effort") is not None:
            resolved[role] = {
                "model": base_model,
                "effort": fit_effort(base_model, fallback[role]["effort"]),
                "source": shared_effort[1],
            }
    return resolved


def chat_view(
    backend, picks, list_command, workspace=None, *, configured=None, file=None, resolve=None, discover=None
) -> dict:
    """The new-task view for one chat that has not started, with ``picks`` (``{role: (model, effort)}``) for it alone.

    A client shows a new chat the stages it will run before it starts and lets the person change them
    for that chat only (owner request 2026-11-11): nothing is saved, and the saved choices keep serving
    every other new task. The view is ``view`` with, for each stage, ``configured`` (project or new-run
    options override, or null), ``chat`` (this chat's pick, or null), ``chat_set.next_command``
    (``list_command`` with the other picks and this stage's ``--chat-stage ROLE MODEL EFFORT``, filled as
    ``set`` is, and any new-run options after ``--``) and ``chat_reset.next_command`` (without this
    stage's pick, or null), and options marked ``unavailable`` against the routes the chat will run.
    ``chat`` at the top says how the chat starts: ``start_args``, the stage flags a client adds to the new
    run's start unchanged (a typed flag, so the launch checks it again and its level is exact), and
    ``next_command``, this view again. Refuses (ValueError) a pick ``choose`` would refuse, or any pick
    when ``single-model`` fixes every stage.
    """
    for role in picks:
        if role not in ORDER:
            raise ValueError(f"{role} is not a stage; the stages are {', '.join(ORDER)}")
    single = (configured or {}).get("single_model")
    tail = list((configured or {}).get("tail") or ())
    if single and picks:
        raise ValueError("--single-model cannot be combined with per-role model flags")
    file, saved, fallback, options, stop, models = _read(backend, workspace, file, resolve, discover)
    resolved = _configured_routes(backend, configured, saved, fallback, options)
    if single is not None:
        current = _build(backend, file, saved, fallback, options, stop, {}, models=models)
        for stage in current["stages"]:
            stage["configured"] = resolved.get(stage["id"])
            stage["chat"] = None
            stage["chat_set"] = None
            stage["chat_reset"] = None
        current["chat"] = {
            "start_args": [],
            "next_command": [*list_command, *tail],
            "changeable": False,
            "reason": "single-model sets one model for every stage; remove it to change one stage for this chat.",
        }
        return current
    baseline = {**saved, **{role: {"model": row["model"], "effort": row["effort"]} for role, row in resolved.items()}}
    effective = _check(backend, picks, baseline, fallback, options, stop)
    # Stage models (the list with no chat picks) offers to measure each probed stage's models.
    current = _build(backend, file, saved, fallback, options, stop, effective, probe=not picks, models=models)
    order = [role for role in ORDER if role in picks]

    def picked(*, without=None):
        words = []
        for role in order:
            if role != without:
                words += [CHAT_FLAG, role, picks[role][0], picks[role][1]]
        return words

    start = []
    for stage in current["stages"]:
        role = stage["id"]
        pick = picks.get(role)
        stage["configured"] = resolved.get(role)
        stage["chat"] = {"model": pick[0], "effort": None if pick[1] == OWN_DEFAULT else pick[1]} if pick else None
        stage["chat_set"] = {
            "next_command": [*list_command, *picked(without=role), CHAT_FLAG, role, "MODEL", "EFFORT", *tail]
        }
        stage["chat_reset"] = {"next_command": [*list_command, *picked(without=role), *tail]} if pick else None
        if pick:
            start += [stage["flag"], pick[0], stage["effort_flag"], pick[1]]
    current["chat"] = {"start_args": start, "next_command": [*list_command, *picked(), *tail]}
    return current


def reset(backend, role=None, workspace=None, *, file=None, resolve=None, discover=None) -> dict:
    """Forget ``role``'s choice on ``backend`` (every stage's when ``role`` is None); return the view."""
    if role is not None and role not in ORDER:
        raise ValueError(f"{role} is not a stage; the stages are {', '.join(ORDER)}")
    file = Path(file) if file is not None else path()
    with util.store_lock(file):  # read and write together, so a save from another window is kept (#3858)
        try:
            every = load(file)
        except ValueError:
            if role is not None:
                raise
            every = {}  # resetting a backend repairs an unreadable file rather than refusing to touch it
        stages = every.get(backend, {})
        for name in ORDER if role is None else (role,):
            stages.pop(name, None)
        if not stages:
            every.pop(backend, None)
        save(every, file)
    try:
        chosen = allowed(backend, file)
    except ValueError:
        chosen = None
    if chosen is not None:
        # A stage whose default is outside the models AutoCode may use takes one of them instead.
        return allow(backend, list(chosen), workspace, file=file, resolve=resolve, discover=discover)
    return view(backend, workspace, file=file, resolve=resolve, discover=discover)


def allow(backend, models, workspace=None, *, file=None, resolve=None, discover=None) -> dict:
    """Save ``models`` as the only ones AutoCode may use on ``backend`` (None: every model); return the view.

    Each model must be one the backend's accounts serve. A stage whose saved choice or default falls
    outside the list moves to the first model in the list it may run beside the other stages (the
    order the person gave), at the level nearest its default, and is saved as its choice, so no stage
    runs a model the person left out. Refuses (ValueError), saving nothing, a model the backend does
    not offer, or a list that leaves a stage no model it may run.
    """
    file, _saved, fallback, _options, stop, (every, _old) = _read(backend, workspace, file, resolve, discover)
    label = BACKEND_LABELS.get(backend, backend)
    if stop:
        raise ValueError(f"cannot list {label}'s models: {stop}")
    by_model = {option["model"]: option for option in every}
    chosen = None if models is None else allowed_models.checked(list(models), by_model, label=label)
    options = every if chosen is None else [by_model[model] for model in chosen]
    # Discovery stays outside the lock; the choices are moved from what is saved under it (#3858).
    with util.store_lock(file):
        choices = load(file)
        picks = _moved(backend, choices.get(backend, {}), fallback, options)
        for role, route in picks.items():
            choices.setdefault(backend, {})[role] = route
        table = allowed_models.read(_table(file).get(allowed_models.TABLE), file)
        if chosen is None:
            table.pop(backend, None)
        else:
            table[backend] = chosen
        save(choices, file, allowed=table)
    return _build(
        backend,
        file,
        choices.get(backend, {}),
        fallback,
        allowed_models.keep(every, chosen),
        stop,
        probe=True,
        models=(every, chosen),
    )


def _moved(backend, saved, fallback, options) -> dict:
    """``{role: {"model", "effort"}}``: the stages that must move so every stage runs a model in ``options``.

    A stage outside them takes the first model, in the person's order, it may run beside the stages
    already settled. When none is free, it takes the first one whose only clashes are with stages the
    person did not choose (a default), and those move in turn, so allowing Sonnet and Opus on Claude
    Code gives the Builder Sonnet and moves the Tester, which checks it, to Opus. A stage the person
    chose inside the list never moves. Raises ValueError when no assignment is found.
    """
    listed = {option["model"] for option in options}
    route = {role: saved.get(role) or fallback[role] for role in ORDER}
    fixed = {role for role in saved if saved[role]["model"] in listed}
    settled = {role for role in ORDER if route[role].get("model") in listed}
    queue = [role for role in ORDER if role not in settled]
    moved: dict[str, dict] = {}
    for _attempt in range(len(ORDER) * max(len(options), 1) + 1):
        if not queue:
            return moved
        role = queue.pop(0)
        others = {other: route[other]["model"] for other in settled if other != role}

        def clashes(model):
            return [other for other in others if unavailable(role, model, {other: others[other]}, backend=backend)]

        found = next((option for option in options if not clashes(option["model"])), None)
        if found is None:
            found = next(
                (option for option in options if not set(clashes(option["model"])) & fixed),
                None,
            )
            if found is None:
                break
            for other in clashes(found["model"]):
                settled.discard(other)
                queue.append(other)
        route[role] = moved[role] = {"model": found["model"], "effort": _level(found, fallback[role]["effort"])}
        settled.add(role)
    raise ValueError(
        f"those models cannot run every stage: a stage never runs the model whose work it checks "
        f"(the {LABELS[role]} found none); allow one more model"
    )


def _level(option, wanted) -> str | None:
    """The level ``option`` takes nearest ``wanted`` (medium when unset); None for its own default."""
    levels = [level for level in effort_choices(option) if level != OWN_DEFAULT]
    if not levels:
        return None
    return route_fit.nearest(wanted or "medium", levels)


def apply(args, backend, *, file=None, say=None) -> list[str]:
    """Give a new run the person's saved choices for ``backend``, in place on ``args``; return the roles.

    A stage whose model a flag or the project's file already set, or whose route another tool serves
    (``--ROLE-provider``), keeps that. ``--single-model`` and a replay take no saved choice, and a shared
    ``--reasoning-effort`` keeps every saved level out. One line names the file and the stages taken.
    Sets ``args.allowed_models``: the models the person allows on ``backend``, or None (every model).
    """
    file = Path(file) if file is not None else path()
    if getattr(args, "single_model", None) or getattr(args, "replay_recording", None):
        args.allowed_models = None
        return []
    # The models AutoCode may use on this backend: automatic selection and escalation stay inside them.
    args.allowed_models = allowed(backend, file)
    saved = load(file).get(backend, {})
    shared_effort = getattr(args, "reasoning_effort", None) is not None
    external = route_backend.requested(getattr(args, "role_transport", ()))
    taken, levels = [], []
    for role in ORDER:
        choice = saved.get(role)
        if not choice or role in external or getattr(args, f"{role}_provider", None):
            continue
        typed_model = getattr(args, f"{role}_model", None)
        if typed_model and typed_model != choice["model"]:
            continue
        used = False
        if not typed_model:
            setattr(args, f"{role}_model", choice["model"])
            used = True
        if not shared_effort and getattr(args, f"{role}_reasoning_effort", None) is None:
            setattr(args, f"{role}_reasoning_effort", choice["effort"] or OWN_DEFAULT)
            levels.append(role)
            used = True
        if used:
            taken.append(role)
    # The levels this applied, so the run records them as the person's stage choice: a ceiling for the
    # review stages (autocode_role_route.STAGE_CHOICE, autocode_review_effort), never a typed flag's level.
    args.stage_choice_efforts = tuple(levels)
    if taken and say is not None:
        say(f"Stage choices from {file}: {', '.join(LABELS[role] for role in taken)}")
    return taken


def new_run(backend, workspace=None, *, file=None):
    """The route arguments of a new run on ``backend`` in which nothing was typed.

    What a run holds once its flags are read and ``apply`` has run, for a view that has no flags: the
    project's own file first (``autocode_project_config``, when ``workspace`` is given), then the saved
    choices. ``route_sources`` maps each role whose model one of them set to ``("project", where)`` or
    ``("stage choices", file)``, and ``"single"`` to where a ``single-model`` was set, so a view can say
    who chose a route. Weighing these arguments (``autocode_route_selector.pinned_roles``) weighs the
    routes the run will take, never the ones it would take had nobody chosen.

    A project file a run would refuse sets nothing here: the run and ``autocode doctor`` report it.
    Raises ValueError for a ``stages.toml`` that cannot be read, as a new run does.
    """
    file = Path(file) if file is not None else path()
    args = types.SimpleNamespace(route_sources={})
    try:
        project = project_config.read(workspace) if workspace is not None else {}
    except (OSError, ValueError):
        project = {}
    for key, (value, source) in project.items():
        if not isinstance(value, str) or (key not in project_config.MODELS and key not in project_config.EFFORTS):
            continue
        dest = names.flag("--" + key).removeprefix("--").replace("-", "_")
        setattr(args, dest, value)
        if dest.endswith("_model"):
            args.route_sources[dest.removesuffix("_model")] = ("project", str(source))
    for role in apply(args, backend, file=file):
        args.route_sources.setdefault(role, ("stage choices", str(file)))
    return args
