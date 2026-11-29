"""Say which part of a saved tool identity changed, without showing a secret.

A saved run checks each tool's identity (executable, version, settings-file digests, the digests of the
environment variables that pick an endpoint, account or policy) before every stage, and pauses
``PAUSED_TRANSPORT_CHANGED`` when it differs. The pause said only that something differed, so a person
could not tell that ``ANTHROPIC_BASE_URL`` had been set in the shell that started a run and not in the
one that resumed it (live run, 2026-11-28). Every drift check takes its sentence from here. A digest is
never shown, only whether the variable or file was there; a plain value (a path, a version) is shown as
it was and is. A missing entry and an entry recorded as None are the same.
"""

from __future__ import annotations

from collections.abc import Mapping

MAX_NAMED = 4


def changed(current, saved, path: tuple = ()) -> list[tuple[tuple, object, object]]:
    """Each differing leaf as ``(key path, saved value, current value)``, in key order."""
    if isinstance(current, Mapping) and isinstance(saved, Mapping):
        found = []
        for key in sorted(set(current) | set(saved), key=str):
            found.extend(changed(current.get(key), saved.get(key), (*path, key)))
        return found
    if isinstance(current, Mapping) and saved is None or isinstance(saved, Mapping) and current is None:
        return changed(current or {}, saved or {}, path)
    return [] if current == saved else [(path, saved, current)]


def _hidden(path: tuple) -> bool:
    return any(word in str(part).lower() for part in path for word in ("sha256", "hash", "digest", "token", "key"))


def _phrase(path: tuple, saved, current) -> str:
    section = str(path[-2]) if len(path) > 1 else ""
    leaf = str(path[-1]) if path else "identity"
    if section.startswith("environment"):
        subject, missing, present = leaf, "not set", "set"
    elif section.startswith("config"):
        subject, missing, present = "the settings file " + leaf, "absent", "present"
    else:
        subject, missing, present = ".".join(str(part) for part in path) or "identity", "absent", "present"
    if saved is None:
        return f"{subject} is {present} now but was {missing} when the run started"
    if current is None:
        return f"{subject} was {present} when the run started but is {missing} now"
    if _hidden(path) or section.startswith(("environment", "config")):
        return f"{subject} has different contents from when the run started"
    return f"{subject} was {saved!r} when the run started and is {current!r} now"


def describe(current, saved) -> str:
    """One clause per difference, joined; empty when nothing differs."""
    found = changed(current, saved)
    phrases = [_phrase(*item) for item in found[:MAX_NAMED]]
    if len(found) > MAX_NAMED:
        phrases.append(f"and {len(found) - MAX_NAMED} more")
    return "; ".join(phrases)


def reason(base: str, current, saved) -> str:
    """``base`` followed by what changed, when anything can be named."""
    detail = describe(current, saved)
    return f"{base}: {detail}" if detail else base
