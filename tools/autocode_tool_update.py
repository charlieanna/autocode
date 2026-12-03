"""Follow a signed-in tool's own update without the person (#4473).

A saved run checks each tool's identity (its executable, version and settings digests) before a stage
starts and when its report is read, and paused ``PAUSED_TRANSPORT_CHANGED`` on any difference. Coding
tools update themselves in the background: the Antigravity CLI moved from 1.5.22 to 1.5.23 while three
runs on the owner's Mac were in flight (2026-12-03), and each stopped for the person, one with a finished
Plan Reviewer's answer set aside and two with no recovery that worked at all. A tool's own version is
not a decision the person has to make (AGENTS.md, "What a person is asked").

``adopt`` settles exactly that case from what it observes: when the only difference between the saved
identity and the current one is the ``version`` (the same executable path, launch policy, settings and
environment digests), it records the update in the run's evidence and saves the current identity in place
of every saved copy of the old one, so the run goes on. Any other difference (another executable, account,
settings file, endpoint or policy) still pauses for the person, as before. The tool's own model and
billing checks still run at every launch.

Layer: domain helper over saved settings; imports only the identity-difference reader.
"""

from __future__ import annotations

from collections.abc import Mapping

try:
    from . import autocode_transport_difference as difference
    from . import autocode_util as util
except ImportError:
    import autocode_transport_difference as difference
    import autocode_util as util

KEY = "tool_updates"
REASON = "The tool updated itself; only its version changed, so the run continues on it (#4473)"


def version_only(current, saved) -> bool:
    """True when ``current`` differs from ``saved`` in the tool's ``version`` alone, and both name one."""
    if not isinstance(current, Mapping) or not isinstance(saved, Mapping):
        return False
    found = difference.changed(current, saved)
    return bool(found) and all(path == ("version",) for path, _old, _new in found) and bool(current.get("version"))


def _copies(settings: dict, saved: Mapping):
    """Every saved identity dict equal to ``saved``: the run's own and each role's binding."""
    candidates = [settings.get("transport_identity")]
    for key, value in (settings.get("transport_identities") or {}).items():
        candidates.append(value.get("identity") if isinstance(value, dict) and str(key).startswith("role:") else value)
    investigation = (settings.get("stuck_investigation") or {}).get("transport")
    if isinstance(investigation, dict):
        candidates.append(investigation.get("identity"))
    seen, found = set(), []
    for candidate in candidates:
        if isinstance(candidate, dict) and candidate == saved and id(candidate) not in seen:
            seen.add(id(candidate))
            found.append(candidate)
    return found


def adopt(settings: dict, saved, current, *, binding: str) -> bool:
    """Save ``current`` over ``saved`` and record it when only the version moved; False, changing nothing, otherwise."""
    if not version_only(current, saved):
        return False
    old = dict(saved)
    copies = _copies(settings, old)
    if isinstance(saved, dict) and not any(target is saved for target in copies):
        copies.append(saved)
    for target in copies:
        target.clear()
        target.update(current)
    settings.setdefault(KEY, []).append(
        {
            "at": util.now(),
            "binding": binding,
            "tool": current.get("engine"),
            "from": old.get("version"),
            "to": current.get("version"),
            "reason": REASON,
        }
    )
    return True
