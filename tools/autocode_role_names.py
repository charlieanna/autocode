"""Display names for legacy stage spellings, over the canonical autocode_roles catalogue.

Names and mode-dependent job identity come only from autocode_roles. This adapter
adds only the legacy stage aliases, never model routes.
"""

try:
    from . import autocode_roles as roles
except ImportError:
    import autocode_roles as roles

# Actual V2 stages are in the canonical catalogue; only legacy aliases belong here.
STAGE_ALIASES = {"diagnose": "resolve", "resolver": "resolve"}


def role_name(stage, workflow_mode=None):
    base = roles.base_stage(stage)
    return roles.screen_name(STAGE_ALIASES.get(base, base), {"settings": {"workflow": {"mode": workflow_mode}}})
