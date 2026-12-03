"""Fit a role's effort to the reasoning variants its model declares (#2006, #2057).

A model serves only the variants its tool declares (GLM 5.3 declares low, high and max, not
medium), while AutoCode derives efforts in several places: a single model for every role, a
route answer at a model stop, the Plan Reviewer's reduced tier, the Builder's light first
attempt, an escalation rung. Each site used to fit the effort itself, or not at all, so a new
derived tier was a new place to forget. This module holds the one rule they share: an effort the
runner chose moves to the nearest declared variant and the move is recorded; an effort a person
named is never moved and refuses with the flag and the declared variants; with no listing the
launch records the effort as unverified and the tool's own check decides. A listing the tool
returned empty is not "no listing": it is evidence the model offers no reasoning variant, so a
runner-chosen or rerouted level drops to the model's default rather than being carried (#3910).

A person's level is named for the model it was saved with. When a route answer moves the role to
another model AutoCode offered and names no level (#3120), the saved level is the person's for the old
model only: it moves to the nearest level the new model offers like a runner-chosen one, and the move
is recorded with that model, so the next launch can say why as its ``effort_choice`` (``answer_choice``).

``launch`` is the one runtime entry point: every stage launch calls it with the effort it is
about to pass, so a climb, a reduced tier, a route answer and a single-model run all fit at the
same boundary.

Pure functions over saved settings. Imports ``autocode_util`` and nothing higher.
"""

from __future__ import annotations

import re
from collections import namedtuple

try:
    from . import autocode_util as util
except ImportError:
    import autocode_util as util

SCALE = ("low", "medium", "high", "xhigh", "max")
_VARIANT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")


def valid_variant(level) -> bool:
    """A single provider variant, never a shell fragment or the reserved default sentinel."""
    return isinstance(level, str) and level != "default" and bool(_VARIANT.fullmatch(level))


class VariantChoices:
    """Argparse choices: standard tiers, model-declared names, or its own default."""

    def __contains__(self, value):
        return value == "default" or valid_variant(value)

    def __iter__(self):
        return iter((*SCALE, "default", "PROVIDER_VARIANT"))


VARIANT_CHOICES = VariantChoices()
# Roles with a --ROLE-reasoning-effort flag of their own (autocode_args); the others take --reasoning-effort.
FLAGGED_ROLES = frozenset(
    {"task_planner", "builder", "tester", "completion", "planner", "requirements", "resolver", "plan_reviewer"}
)
DECLARED = "declared_variants"  # settings key: {model: [levels]} a run read from the tool's listing
# settings key: {model: [levels]} a preflight probe passed at. Proof that each level works, never a
# listing: a level no probe tried is still unknown, so it neither moves nor pauses (#2057).
CERTIFIED = "certified_variants"
# Derived evidence about effort, never a route choice: a settings-identity digest leaves it out
# so a launch-time fit does not look like a person changing what a held recovery acts on (#2057).
DERIVED = ("effort_fits", DECLARED, CERTIFIED)
USER_EXPLICIT = "user_explicit"  # settings.effort_origins value: a person named the effort
STAGE_CHOICE = "stage_choice"  # settings.effort_origins value: the person's saved stage choice (autocode_role_route)
# A person-named effort the model does not declare: a pause with a named answer (autocode_effort_question).
STATUS = "PAUSED_EFFORT_UNSUPPORTED"
ROUTE_ANSWER = "route_answer"  # effort_fits reason: a route answer moved the saved level to the named model (#3120)
ROUTE_ANSWER_FIT = "route_answer_fit"  # effort_choice reason the launch records for that move

# reason: declared (the model serves it), fitted (moved to the nearest declared variant),
# unverified (no listing; the launch check decides).
Fit = namedtuple("Fit", "model effort from_effort reason explicit")


class EffortUnsupported(util.Paused, ValueError):
    """A person-named effort the model does not declare: said once, with the flag that changes it."""

    def __init__(self, model, effort, declared, role):
        self.model, self.effort, self.declared, self.role = model, effort, list(declared), role
        super().__init__(
            STATUS,
            f"{model} does not declare reasoning variant {effort!r} for {flag(role)}; it declares "
            f"{', '.join(declared)}. Name one of those with {flag(role)} (or --reasoning-effort for every role)",
        )


# What a model's tools have declared, by the model's own name (the last part of a route, so
# zai-coding-plan/glm-5.3, zhipuai-coding-plan/glm-5.3 and kilo/z-ai/glm-5.3 are one entry), as their
# listings printed it. Not read at launch, where the live listing decides: it is the one place a level
# AutoCode writes into a shipped default, a profile or a recorded measurement is checked against, so a
# default never names a level the model does not have (#3630: the Builder asked GLM-5.3 for medium).
KNOWN_DECLARED = {
    "glm-5.3": ("low", "high", "max"),
    "glm-5.4": ("low", "high", "max"),
}


def known_declared(model: str) -> tuple | None:
    """The levels ``model``'s tools are known to declare (``KNOWN_DECLARED``), or None when not recorded."""
    return KNOWN_DECLARED.get(str(model).rsplit("/", 1)[-1]) if model else None


def nearest(effort: str, declared) -> str | None:
    """The variant among ``declared`` nearest to ``effort``: itself, else the next stronger one, else the
    strongest weaker one. None when nothing is declared (unknown: the launch check decides)."""
    if effort in (declared or ()):
        return effort
    declared = [level for level in declared or () if level in SCALE]
    if not declared:
        return None
    if effort not in SCALE:
        return declared[0]
    rank = SCALE.index(effort)
    stronger = [level for level in SCALE[rank + 1 :] if level in declared]
    weaker = [level for level in reversed(SCALE[:rank]) if level in declared]
    return (stronger or weaker)[0]


def flag(role: str) -> str:
    """The effort flag that names ``role``'s variant: its own, or --reasoning-effort for a role without one."""
    return f"--{role.replace('_', '-')}-reasoning-effort" if role in FLAGGED_ROLES else "--reasoning-effort"


def declared_for(settings: dict, model: str) -> list | None:
    """The variants the tool lists for ``model``: the listing a new run saved (``DECLARED``) and the one
    it read when it chose its routes (``route_selection.candidates``). Both listings are evidence about
    one model, so they are merged rather than one masking the other; None when the run holds no listing
    for it. A level a probe passed is ``certified_for``, not a listing."""
    settings = settings or {}
    recorded = (settings.get(DECLARED) or {}).get(model)
    listed = isinstance(recorded, list)
    levels = [level for level in recorded if valid_variant(level)] if isinstance(recorded, list) else []
    candidates = (settings.get("route_selection") or {}).get("candidates") or {}
    for rows in candidates.values():
        for row in rows or ():
            if isinstance(row, dict) and row.get("model") == model and isinstance(row.get("levels"), list):
                listed = True
                levels.extend(level for level in row["levels"] if valid_variant(level))
    if not listed:
        return None
    standard = [level for level in SCALE if level in levels]
    return standard + list(dict.fromkeys(level for level in levels if level not in SCALE))


def certified_for(settings: dict, model: str) -> list:
    """The levels a preflight probe passed for ``model`` (#2057): each one proven, the rest unknown."""
    recorded = ((settings or {}).get(CERTIFIED) or {}).get(model)
    return [level for level in recorded if valid_variant(level)] if isinstance(recorded, list) else []


def offered(settings: dict, model) -> list[str] | None:
    """The levels the run knows ``model`` serves, lowest first: its tool's listing (``declared_for``) and
    every level a probe passed (``certified_for``), each on AutoCode's scale. None when the run holds no
    listing for the model. A listed variant off the scale (a tool's ``minimal``) is not a level any rule
    can choose, so it is left out rather than ordered.

    The one answer every effort rule reads (review ceiling, hard plan, format repair, light Builder,
    Requirements triage, output-cap recovery, route ladder), so none can disagree with another about
    what a model offers."""
    if not isinstance(model, str):
        return None
    listed = declared_for(settings, model)
    if listed is None:
        return None
    levels = (set(listed) | set(certified_for(settings, model))) & set(SCALE)
    return [level for level in SCALE if level in levels]


def person_named(settings: dict, role: str) -> bool:
    """Whether a person named ``role``'s effort, by a flag, an answer or a saved stage choice.

    A stage choice is a ceiling for the review stages (autocode_review_effort), but the saved level
    itself is still the person's: it never moves, and one its model does not declare pauses."""
    return ((settings or {}).get("effort_origins") or {}).get(role) in (USER_EXPLICIT, STAGE_CHOICE)


def fit(settings: dict, role: str, *, effort=None, model=None, declared=None, rerouted=False) -> Fit:
    """Fit ``effort`` (default: the saved route's) to the variants ``role``'s model declares.

    ``effort`` is the level the caller is about to pass, which may be a tier derived from the
    saved one (the Builder's light attempt, the Plan Reviewer's reduced depth). Only the saved
    level can be a person's; a tier the runner derived always moves. ``model`` overrides the
    saved route's model when the launch uses another (a reviewer fallback). Raises
    EffortUnsupported when a person's level is not declared, unless ``rerouted``: a route answer
    moved the role to a model its saved level was not named for (#3120), so that level moves too.
    """
    route = ((settings or {}).get("roles") or {}).get(role) or {}
    model = model or route.get("model")
    saved = route.get("reasoning_effort")
    requested = effort if effort is not None else saved
    listing = declared if declared is not None else declared_for(settings, model)
    levels = [level for level in listing or () if level in SCALE]
    explicit = not rerouted and person_named(settings, role) and requested == saved
    if requested is not None and declared is None and requested in certified_for(settings, model):
        return Fit(model, requested, requested, "declared", explicit)  # a probe proved this level
    if requested is not None and listing and requested in listing:
        return Fit(model, requested, requested, "declared", explicit)
    if explicit and requested is not None and listing and requested not in listing:
        raise EffortUnsupported(model, requested, listing, role)
    if not levels:
        # A listing the tool returned with no usable variant is evidence the model offers none, not an
        # unknown listing: a runner-chosen or rerouted level cannot run there, so it drops to the model's
        # own default instead of being carried as unverified for preflight to refuse (#3910). A level a
        # person named is never moved by the runner; with no listing at all the launch check still decides.
        if listing is not None and requested is not None and not explicit:
            return Fit(model, None, requested, "fitted", False)
        return Fit(model, requested, requested, "unverified", explicit)
    if requested is None or requested in levels:
        return Fit(model, requested, requested, "declared", explicit)
    if explicit:
        raise EffortUnsupported(model, requested, levels, role)
    return Fit(model, nearest(requested, levels), requested, "fitted", False)


def record(settings: dict, role: str, result: Fit, *, cause=None) -> dict | None:
    """Save a fitted move as ``settings.effort_fits[role]``; a declared level records nothing.

    A route answer's move (``cause`` ``ROUTE_ANSWER``) also names the model it was fitted to, so
    ``answer_choice`` never credits it to a later model."""
    if result.reason != "fitted":
        return None
    row = {"from": result.from_effort, "to": result.effort, "reason": cause or "route_fit"}
    if cause == ROUTE_ANSWER:
        row["model"] = result.model
    settings.setdefault("effort_fits", {})[role] = row
    return row


def answer_choice(settings: dict, role: str, model, effort) -> dict | None:
    """The ``effort_choice`` a launch records when a route answer moved ``role``'s saved level (#3120).

    None unless the role's recorded fit is a route answer's, to this ``model`` and this ``effort``: a
    later answer, a level the person named since or a launch on another model is not that move."""
    row = ((settings or {}).get("effort_fits") or {}).get(role)
    if not isinstance(row, dict) or row.get("reason") != ROUTE_ANSWER:
        return None
    if row.get("model") != model or row.get("to") != effort or not isinstance(row.get("from"), str):
        return None
    if effort is None:
        # The destination listed no reasoning variant at all, so the saved level dropped to its default (#3910).
        text = f"{model} offers no reasoning variants, so this stage runs at its default instead of {row['from']}"
    else:
        text = f"{model} does not offer {row['from']}, so this stage runs at {effort}, the nearest level it offers"
    return {
        "level": effort,
        "saved": row["from"],
        "model": model,
        "reason": ROUTE_ANSWER_FIT,
        "text": text,
    }


def record_unverified(settings: dict, role: str, result: Fit, *, stage=None) -> dict | None:
    """Save an unlisted effort the launch used; an existing fit for the role stays as recorded."""
    if result.reason != "unverified" or result.effort is None:
        return None
    if role in (settings.get("effort_fits") or {}):
        return None
    row = {"from": result.from_effort, "to": result.effort, "reason": "unverified"}
    if stage:
        row["stage"] = stage
    settings.setdefault("effort_fits", {})[role] = row
    return row


def unsupported(settings: dict) -> list[EffortUnsupported]:
    """Every saved role whose person-named effort its model does not declare, in role order."""
    found = []
    for role in sorted((settings or {}).get("roles") or {}):
        try:
            fit(settings, role)
        except EffortUnsupported as error:
            found.append(error)
    return found


def guard(settings: dict) -> None:
    """Pause while any role's person-named effort is one its model does not declare (#2057).

    Checked for every role at every launch, so a level the Builder cannot run pauses the run
    before the Planner spends anything, not after planning is paid for.
    """
    if rows := unsupported(settings):
        raise rows[0]


def launch(settings: dict, role: str, effort, stage=None, *, model=None):
    """The effort this launch passes: fit it once at the boundary, record the decision, return it.

    Every role's named level is checked first (``guard``), so the run pauses before any launch.
    """
    guard(settings)
    result = fit(settings, role, effort=effort, model=model)
    record(settings, role, result)
    record_unverified(settings, role, result, stage=stage)
    return result.effort


def identity(settings: dict) -> dict:
    """The settings an approval, retry or recovery binds: derived effort evidence left out."""
    return {key: value for key, value in (settings or {}).items() if key not in DERIVED}


def same(left, right) -> bool:
    """Whether two saved settings authorize the same routes, a launch-time fit aside.

    The fit records how an effort was derived, never which route was approved, so a copy
    captured before a launch still matches the settings after it (#2057).
    """
    return left == right or identity(left) == identity(right)


def digests(settings: dict) -> tuple:
    """The digests a captured settings identity may have: with and without derived evidence."""
    return (util.digest(settings), util.digest(identity(settings)))


def reconcile(roles: dict, model: str, declared, *, explicit=()) -> dict:
    """Move every runner-chosen effort the model cannot serve to its nearest declared variant, in place.

    The single-model case (#2006): returns ``{role: {"from": old, "to": new}}`` for the roles moved.
    A role in ``explicit`` (a person named its effort, per role or for every role) that the model
    cannot serve raises instead of being moved. Nothing declared: nothing moves.
    """
    declared = [level for level in declared or () if valid_variant(level)]
    if not declared:
        return {}
    moved: dict[str, dict] = {}
    for role, route in roles.items():
        effort = route.get("reasoning_effort")
        if not effort or effort in declared:
            continue
        if role in explicit:
            raise EffortUnsupported(model, effort, declared, role)
        target = nearest(effort, declared)
        route["reasoning_effort"] = target
        moved[role] = {"from": effort, "to": target}
    return moved


def notice(moved: dict, model: str, declared) -> str | None:
    """One line saying which roles' efforts moved and why; None when none did."""
    if not moved:
        return None
    changes = ", ".join(f"{role} {row['from']} -> {row['to']}" for role, row in sorted(moved.items()))
    levels = ", ".join(level for level in declared if level in SCALE)
    return (
        f"--single-model {model} declares the reasoning variants {levels}: moved {changes}. "
        "Pin one yourself with the role's --ROLE-reasoning-effort flag."
    )
