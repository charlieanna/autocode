"""Saved per-stage model/effort choices and ``[allowed]`` model lists (``stages.toml``).

Preserves on-disk compatibility with legacy ``~/.config/autocode/stages.toml``
while enforcing fail-closed validation, refusing retired backends (``direct`` /
``autocode``), and keeping zero ``tools/`` imports.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, TypeVar

from .identity import (
    ALL_KNOWN_ROLES,
    V1_STAGES,
    canonical_role,
    valid_model_name,
    validate_backend_name,
)
from .protocol import user_config_path

ALLOWED_TABLE = "allowed"
EFFORT_SCALE: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")
OWN_DEFAULT = "default"

RouteOrigin = Literal["single_model", "user_explicit", "project", "stage_choice", "runner_default"]
EffortOrigin = Literal["single_model", "user_explicit", "project", "stage_choice", "runner_default", "shared_effort"]

_VARIANT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_T = TypeVar("_T")

STAGES_HEADER = (
    "# The model and reasoning level each stage of a new task runs, per backend.\n"
    "# Written by `autocode stages` and `autocode setup`; change them there. A flag on the command line\n"
    "# or the project's .autocode/config.toml still wins for that run.\n"
)


@dataclass(frozen=True, slots=True)
class StageChoice:
    """Saved or overridden model and reasoning effort for one stage."""

    model: str
    effort: str | None = None


@dataclass(slots=True)
class StageConfig:
    """Full parsed contents of ``stages.toml``."""

    choices: dict[str, dict[str, StageChoice]] = field(default_factory=dict)
    allowed: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def for_backend(self, backend: str) -> dict[str, StageChoice]:
        """Return a copy of the saved stage choices for ``backend``."""
        return dict(self.choices.get(backend, {}))

    def allowed_for(self, backend: str) -> tuple[str, ...] | None:
        """Return the allowed model tuple for ``backend``, or ``None`` if unrestricted."""
        return self.allowed.get(backend)


@dataclass(frozen=True, slots=True)
class ResolvedStageRoute:
    """Effective stage model, effort, and provenance after precedence resolution."""

    role: str
    backend: str
    model: str
    effort: str | None
    origin: RouteOrigin
    effort_origin: EffortOrigin


def valid_effort(level: object) -> bool:
    """True for a single safe provider reasoning variant (never ``'default'`` or shell metacharacters)."""
    return isinstance(level, str) and level != OWN_DEFAULT and bool(_VARIANT_RE.fullmatch(level))


def nearest_effort(effort: str, declared: Sequence[str] | None) -> str | None:
    """Nearest variant among ``declared`` to ``effort``: exact, else next stronger, else strongest weaker."""
    if not declared:
        return None
    if effort in declared:
        return effort
    standard = [level for level in declared if level in EFFORT_SCALE]
    if not standard:
        return None
    if effort not in EFFORT_SCALE:
        return standard[0]
    rank = EFFORT_SCALE.index(effort)
    stronger = [level for level in EFFORT_SCALE[rank + 1 :] if level in standard]
    weaker = [level for level in reversed(EFFORT_SCALE[:rank]) if level in standard]
    return (stronger or weaker)[0]


def stages_config_path(env: Mapping[str, str] | None = None) -> Path:
    """Path to clean-core ``clean_stages.toml`` beside ``config.toml`` (isolated from legacy ``stages.toml``)."""
    return user_config_path(env).with_name("clean_stages.toml")


def _read_raw_toml(file: Path) -> dict[str, object]:
    if not file.is_file():
        return {}
    try:
        parsed = tomllib.loads(file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as error:
        raise ValueError(f"{file} cannot be read as TOML: {error}; fix it or run `autocode stages reset`") from error
    return dict(parsed)


def _parse_allowed_table(
    raw_allowed: object,
    file: Path,
    *,
    allow_custom_backends: bool = False,
) -> dict[str, tuple[str, ...]]:
    if raw_allowed is None:
        return {}
    if not isinstance(raw_allowed, dict):
        raise ValueError(f"{file}: [{ALLOWED_TABLE}] must be a table of backends")
    found: dict[str, tuple[str, ...]] = {}
    for raw_backend, models in raw_allowed.items():
        backend = validate_backend_name(raw_backend, allow_custom=allow_custom_backends)
        if not isinstance(models, list) or not models:
            raise ValueError(f"{file}: [{ALLOWED_TABLE}] {backend} must list at least one model")
        validated_models: list[str] = []
        for model in models:
            if not isinstance(model, str) or not valid_model_name(model):
                raise ValueError(f"{file}: [{ALLOWED_TABLE}] {backend} lists {model!r}, which is not a model name")
            validated_models.append(model)
        if len(set(validated_models)) != len(validated_models):
            raise ValueError(f"{file}: [{ALLOWED_TABLE}] {backend} lists a model twice")
        found[backend] = tuple(validated_models)
    return found


def load_stage_config(
    file: Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    allow_custom_backends: bool = False,
) -> StageConfig:
    """Load and strictly validate ``stages.toml`` (choices + ``[allowed]``).

    Raises ``ValueError`` (or ``RetiredBackendError`` / ``UnknownBackendError``) fail-closed
    on malformed TOML, retired backends, unknown stages, duplicate legacy aliases, bad model
    names, or invalid reasoning variants.
    """
    target = file if file is not None else stages_config_path(env)
    table = _read_raw_toml(target)
    allowed = _parse_allowed_table(
        table.get(ALLOWED_TABLE),
        target,
        allow_custom_backends=allow_custom_backends,
    )
    choices: dict[str, dict[str, StageChoice]] = {}
    for raw_backend, stages in table.items():
        if raw_backend == ALLOWED_TABLE:
            continue
        if not isinstance(stages, dict):
            raise ValueError(f"{target}: [{raw_backend}] must be a table of stages")
        backend = validate_backend_name(raw_backend, allow_custom=allow_custom_backends)
        backend_choices: dict[str, StageChoice] = {}
        for written, raw_choice in stages.items():
            role = canonical_role(str(written))
            if role in backend_choices:
                raise ValueError(f"{target}: [{backend}] names {role} twice; keep one of {written} and {role}")
            if role not in ALL_KNOWN_ROLES:
                raise ValueError(
                    f"{target}: [{backend}] {role} is not a stage; valid stages are {', '.join(ALL_KNOWN_ROLES)}"
                )
            if not isinstance(raw_choice, dict):
                raise ValueError(f"{target}: [{backend}] {role} must be a table with a model name")
            model = raw_choice.get("model")
            effort = raw_choice.get("effort")
            if not isinstance(model, str) or not valid_model_name(model):
                raise ValueError(f"{target}: [{backend}] {role} needs a valid model name")
            if effort is not None and not valid_effort(effort):
                raise ValueError(f"{target}: [{backend}] {role} effort must be a valid reasoning variant")
            backend_choices[role] = StageChoice(
                model=model,
                effort=effort if isinstance(effort, str) else None,
            )
        if backend_choices:
            choices[backend] = backend_choices
    return StageConfig(choices=choices, allowed=allowed)


def save_stage_config(
    config: StageConfig,
    file: Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    allow_custom_backends: bool = False,
) -> Path:
    """Atomically write ``stages.toml`` after validating every backend, stage, model, and effort."""
    target = file if file is not None else stages_config_path(env)
    lines: list[str] = [STAGES_HEADER]
    if config.allowed:
        lines.append(f"[{ALLOWED_TABLE}]")
        for raw_backend in sorted(config.allowed):
            backend = validate_backend_name(raw_backend, allow_custom=allow_custom_backends)
            models = list(config.allowed[raw_backend])
            if not models or len(set(models)) != len(models) or not all(valid_model_name(m) for m in models):
                raise ValueError(f"[{ALLOWED_TABLE}] {backend} must contain unique valid model names")
            lines.append(f"{backend} = {json.dumps(models)}")
        lines.append("")
    ordered_roles = (*V1_STAGES, *(role for role in ALL_KNOWN_ROLES if role not in V1_STAGES))
    for raw_backend in sorted(config.choices):
        backend = validate_backend_name(raw_backend, allow_custom=allow_custom_backends)
        stages = config.choices[raw_backend]
        if not stages:
            continue
        lines.append(f"[{backend}]")
        for role in ordered_roles:
            if role not in stages:
                continue
            choice = stages[role]
            if not valid_model_name(choice.model):
                raise ValueError(f"[{backend}] {role} has invalid model name {choice.model!r}")
            if choice.effort is not None and not valid_effort(choice.effort):
                raise ValueError(f"[{backend}] {role} has invalid effort {choice.effort!r}")
            fields = [f"model = {json.dumps(choice.model)}"]
            if choice.effort:
                fields.append(f"effort = {json.dumps(choice.effort)}")
            lines.append(f"{role} = {{ {', '.join(fields)} }}")
        for extra_role in sorted(set(stages) - set(ordered_roles)):
            raise ValueError(f"[{backend}] {extra_role} is not a known stage")
        lines.append("")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=target.parent, prefix=".stages-", suffix=".toml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines))
        os.replace(tmp_path, target)
    except BaseException:
        Path(tmp_path).unlink(missing_ok=True)
        raise
    return target


def filter_allowed_models(
    items: Sequence[_T],
    allowed: Sequence[str] | None,
    *,
    model_of: Callable[[_T], str],
) -> list[_T]:
    """Keep only items whose model appears in ``allowed`` (or all items if ``allowed`` is ``None``)."""
    if allowed is None:
        return list(items)
    allowed_set = set(allowed)
    return [item for item in items if model_of(item) in allowed_set]


def resolve_stage_routes(
    backend: str,
    defaults: Mapping[str, StageChoice],
    *,
    saved: Mapping[str, StageChoice] | None = None,
    project_overrides: Mapping[str, StageChoice] | None = None,
    cli_overrides: Mapping[str, StageChoice] | None = None,
    single_model: str | None = None,
    shared_effort: str | None = None,
    allow_custom_backend: bool = False,
) -> dict[str, ResolvedStageRoute]:
    """Resolve effective stage routes with strict precedence and origin tracking.

    Precedence (highest to lowest):
      1. ``single_model`` (overrides every stage, ignoring saved choices)
      2. ``cli_overrides`` (explicit flags)
      3. ``project_overrides`` (``.autocode/config.toml``)
      4. ``saved`` (``~/.config/autocode/stages.toml``)
      5. ``defaults`` (backend defaults)

    ``shared_effort`` overrides saved/default levels while leaving explicit per-role CLI
    efforts intact.
    """
    validated_backend = validate_backend_name(backend, allow_custom=allow_custom_backend)
    saved_map: Mapping[str, StageChoice] = saved or {}
    project_map: Mapping[str, StageChoice] = project_overrides or {}
    cli_map: Mapping[str, StageChoice] = cli_overrides or {}

    if single_model is not None and not valid_model_name(single_model):
        raise ValueError(f"invalid --single-model value {single_model!r}")
    if shared_effort is not None and shared_effort != OWN_DEFAULT and not valid_effort(shared_effort):
        raise ValueError(f"invalid --reasoning-effort value {shared_effort!r}")

    resolved: dict[str, ResolvedStageRoute] = {}
    for role, default_choice in defaults.items():
        if single_model is not None:
            eff = None if shared_effort == OWN_DEFAULT else (shared_effort or default_choice.effort)
            eff_origin: EffortOrigin = "shared_effort" if shared_effort is not None else "single_model"
            resolved[role] = ResolvedStageRoute(
                role=role,
                backend=validated_backend,
                model=single_model,
                effort=eff,
                origin="single_model",
                effort_origin=eff_origin,
            )
            continue

        cli = cli_map.get(role)
        proj = project_map.get(role)
        sav = saved_map.get(role)

        origin: RouteOrigin
        if cli is not None:
            model, origin = cli.model, "user_explicit"
        elif proj is not None:
            model, origin = proj.model, "project"
        elif sav is not None:
            model, origin = sav.model, "stage_choice"
        else:
            model, origin = default_choice.model, "runner_default"

        effort: str | None
        effort_origin: EffortOrigin
        if cli is not None and cli.effort is not None:
            effort = None if cli.effort == OWN_DEFAULT else cli.effort
            effort_origin = "user_explicit"
        elif shared_effort is not None:
            effort = None if shared_effort == OWN_DEFAULT else shared_effort
            effort_origin = "shared_effort"
        elif proj is not None and proj.effort is not None and proj.model == model:
            effort = None if proj.effort == OWN_DEFAULT else proj.effort
            effort_origin = "project"
        elif sav is not None and sav.model == model:
            effort = sav.effort
            effort_origin = "stage_choice"
        else:
            effort = default_choice.effort
            effort_origin = "runner_default"

        resolved[role] = ResolvedStageRoute(
            role=role,
            backend=validated_backend,
            model=model,
            effort=effort,
            origin=origin,
            effort_origin=effort_origin,
        )
    return resolved
