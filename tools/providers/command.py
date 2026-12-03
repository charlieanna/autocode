"""Config-registered command tools.

A tool joins Autocode by shipping a TOML file. This module turns that file into
the same facade OpenCode exposes. With ``output = "report_file"`` the tool
writes its final JSON report to the path Autocode passes. With
``output = "opencode_events"`` the tool prints OpenCode-format JSON events, and
Autocode reads sessions, usage, command evidence and the final report from them.
"""

from __future__ import annotations

try:
    from .. import autocode_access_identity as access_identity
    from .. import autocode_agent_env as agent_env
    from .. import autocode_changed_code_review as changed_code_review
    from .. import autocode_prompts as prompts
    from .. import autocode_provider_env as provider_env
except ImportError:
    import autocode_access_identity as access_identity
    import autocode_agent_env as agent_env
    import autocode_changed_code_review as changed_code_review
    import autocode_prompts as prompts
    import autocode_provider_env as provider_env


import hashlib
import json
import os
import re
import subprocess
import tomllib
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path

try:
    from . import auth_routes, codex_sandbox, env_prep
    from . import opencode as _opencode_events
except ImportError:  # Script-style execution from tools/.
    from providers import auth_routes, codex_sandbox, env_prep
    from providers import opencode as _opencode_events


try:
    from .. import autocode_tool_handoff as tool_handoff
    from .. import autocode_verifier_independence as verifier_independence
except ImportError:
    import autocode_tool_handoff as tool_handoff
    import autocode_verifier_independence as verifier_independence

try:
    from .. import autocode_model_listing_failure as model_listing_failure
    from .. import autocode_names as names
except ImportError:
    import autocode_model_listing_failure as model_listing_failure
    import autocode_names as names


REQUIRED_ROLES = ("task_planner", "builder", "tester", "completion", "planner", "plan_reviewer")
OPTIONAL_ROLES = ("requirements",)
PLACEHOLDERS = {
    "model",
    "effort",
    "workspace",
    "report",
    "schema",
    "prompt_file",
    "run_dir",
    "role",
    "sandbox",
    "sandbox_args",
}
RESUME_PLACEHOLDERS = (PLACEHOLDERS - {"sandbox_args"}) | {"session"}
OUTPUTS = ("report_file", "opencode_events")
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
_NAME = re.compile(r"[a-z][a-z0-9_]{0,62}$")
_LITERAL_OPEN = "\x00AUTOCODE_LITERAL_OPEN\x00"
_LITERAL_CLOSE = "\x00AUTOCODE_LITERAL_CLOSE\x00"


class CommandProvider:
    """One loaded provider config. Attribute names match the OpenCode facade."""

    CONFIGURED = True

    def __init__(self, config: dict, path: Path):
        config = {**config, "roles": names.renamed_routes(config["roles"], "provider config [roles]")}
        self._config = config
        self._path = path
        self.NAME = config["name"]
        # The tool's name as a person knows it (``label = "Codex"``), where one line names the tool for them.
        self.LABEL = config.get("label") or self.NAME
        self.OUTPUT = config.get("output", "report_file")
        self.SUPPORTS_SESSIONS = self.OUTPUT == "opencode_events"
        self.PROMPT_MODE = config.get("prompt", "stdin")
        self.DEFAULT_MODELS = {role: spec["model"] for role, spec in config["roles"].items()}
        self.DEFAULT_REASONING_EFFORTS = {role: spec["effort"] for role, spec in config["roles"].items()}
        self.DEFAULT_LIGHT_EFFORTS = {
            role: spec["light_effort"] for role, spec in config["roles"].items() if "light_effort" in spec
        }
        if "planner" in self.DEFAULT_MODELS and "requirements" not in self.DEFAULT_MODELS:
            self.DEFAULT_MODELS["requirements"] = self.DEFAULT_MODELS["planner"]
            self.DEFAULT_REASONING_EFFORTS["requirements"] = self.DEFAULT_REASONING_EFFORTS["planner"]
        # The models the config lists, or None when it lists them with models_command or not at all.
        self.LISTED_MODELS = config.get("models")
        # The tool's own stronger Builder and the model its checkers move to ([builder_retry]), or None.
        self.BUILDER_RETRY = config.get("builder_retry")

    def local_settings(self, workspace=None, *, env=None):
        effective = self._preflight_environment(env)
        command = self._config["command"]
        cwd = workspace if env is not None else None
        executable = env_prep.resolve_executable(command[0], effective, cwd=cwd, allow_default_path=env is None)
        if not executable:
            raise RuntimeError(
                f"{self._config['name']} command {command[0]!r} is not on PATH; no provider request was launched"
            )
        version = None
        version_command, version_options = self._version_check(workspace, env)
        if version_command:
            self.warm_checks(workspace, env=env)
            try:
                result = env_prep.preflight_listing(version_command, effective, **version_options)
            except subprocess.TimeoutExpired as error:
                bounds = env_prep.listing_bounds(version_options["timeout"])
                raise RuntimeError(
                    f"{self.NAME} version check timed out after {bounds}; no agent was launched"
                ) from error
            except OSError as error:
                raise RuntimeError(
                    f"{self._config['name']} version check cannot start; no agent was launched"
                ) from error
            if result.returncode:
                raise RuntimeError(f"{self._config['name']} version command failed; no agent was launched")
            version = (result.stdout or result.stderr).strip()
        if self._config.get("sandbox_adapter") == codex_sandbox.ADAPTER:
            codex_sandbox.check_version(version)
        return {
            "engine": self._config["name"],
            "identity_version": 1,
            "executable": executable,
            "version": version,
            "config_path": str(self._path),
            "config_sha256": hashlib.sha256(self._path.read_bytes()).hexdigest(),
        }

    # Each model-free check's command and options, read by the check itself and by warm_checks, so a
    # warmed answer is the one the check then asks for (env_prep keys a kept answer by both).
    def _version_check(self, workspace, env):
        options = {"cwd": workspace if env is not None else None, "timeout": 15}
        return self._config.get("version_command"), self._check_options(env, options)

    def _auth_check(self, workspace, env):
        auth = self._config.get("auth") or {}
        options = {"cwd": workspace, "timeout": auth.get("timeout_seconds", 15)}
        return (auth.get("command") if auth.get("routes") else None), self._check_options(env, options)

    def _models_check(self, workspace, env):
        command = None if self._config.get("models") is not None else self._config.get("models_command")
        return command, self._check_options(env, {"cwd": workspace, "timeout": 30})

    @staticmethod
    def _check_options(env, options):
        return {**options, "require_executable": env is not None, "capture_output": True, "text": True}

    def _warm_calls(self, workspace, env):
        """The model-free checks a run of this tool asks before its first stage, as (command, options)."""
        return [
            self._version_check(workspace, env),
            self._auth_check(workspace, env),
            self._models_check(workspace, env),
        ]

    def warm_checks(self, workspace=None, *, env=None) -> int:
        """Ask this tool's model-free checks at the same time, so the checks that follow, one after another,
        are answered from the kept answers (env_prep). Each Kilo start costs 5-9 s on macOS, and a run with
        saved stage choices asked its version, login and model checks in turn: 17 s of a 77 s "hi" on
        2026-11-15. (Route discovery, when it runs, already reads three of them together.)

        The first of those checks a run asks calls this, once per run (env_prep.once_in_run), so an
        invocation that asks none (a held run's resume) starts no tool. Decides nothing: an answer is kept
        only as env_prep keeps any check's (a whole, successful one), a command failure is dropped here, a timeout
        counts as a listing's first attempt (preflight_listing), and each check still judges its own
        answer. Unconfirmed process custody still blocks the batch. Does nothing while checks are not
        being kept. Returns how many checks it asked."""
        calls = [(command, options) for command, options in self._warm_calls(workspace, env) if command]
        if len(calls) < 2:
            return 0
        effective = self._preflight_environment(env)

        def ask(call):
            command, options = call
            try:
                env_prep.preflight_run(command, effective, warming=True, **options)
            except env_prep.captured.ProcessError:
                raise
            except Exception:
                pass

        def warm():
            allowance = max(options["timeout"] for _, options in calls) + env_prep.captured.HELPER_RESERVE
            with env_prep.captured.custody.group(timeout=allowance), ThreadPoolExecutor(max_workers=len(calls)) as pool:
                pending = [pool.submit(copy_context().run, ask, call) for call in calls]
                for future in pending:
                    future.result()

        return len(calls) if env_prep.once_in_run(("warm", self.NAME, str(workspace), env is None), warm) else 0

    def transport_drift(self, current, checkpoint):
        # The same config bytes read from another checkout are the same transport (#2773).
        return current != checkpoint and not access_identity.path_only(current, checkpoint)

    def check_models(self, roles, workspace=None, *, env=None, inventory=None):
        available = self._available_models(workspace, env) if inventory is None else inventory
        for entry in roles.values():
            model = entry.get("model")
            if not isinstance(model, str) or not model.strip() or any(char.isspace() for char in model):
                raise RuntimeError(f"{self._config['name']} model names must be non-empty and contain no whitespace")
        missing = [
            entry["model"] for entry in roles.values() if available is not None and entry["model"] not in available
        ]
        if missing and inventory is None and self._config.get("models") is None and self._config.get("models_command"):
            available = self._available_models(workspace, env, fresh=True)
            missing = [
                entry["model"] for entry in roles.values() if available is not None and entry["model"] not in available
            ]
            if missing:
                command, options = self._models_check(workspace, env)
                if command:
                    env_prep.forget(command, self._preflight_environment(env), **options)
        if missing:
            raise RuntimeError(
                f"Models unavailable in {self._config['name']}: "
                + ", ".join(sorted(set(missing)))
                + f"; `autocode models --provider {self._config['name']}` lists what it offers"
            )

    def available_models(self, workspace=None, *, env=None):
        """Models from models/models_command; None when the config lists neither."""
        return self._available_models(workspace, env)

    def list_models(self, workspace=None, *, env=None):
        """Models from models/models_command, or the configured role models when neither is set."""
        available = self._available_models(workspace, env)
        return sorted(available if available is not None else set(self.DEFAULT_MODELS.values()))

    def check_subscription_routes(self, roles, workspace=None, *, env=None):
        """Verify configured subscription routes. Tools without [auth] are not checked."""
        auth = self._config.get("auth")
        if not auth:
            return None
        name = self._config["name"]
        routes = auth.get("routes") or []
        if not routes:
            return None
        # A selected model no declared route covers would otherwise skip verification
        # entirely (#888): refuse instead of launching on an unverified billing route.
        # This reverses the earlier "a model outside every declared route is not this
        # check's business" position at the maintainer's direction (2026-10-10).
        unrouted = sorted(
            {
                str(entry["model"])
                for entry in roles.values()
                if entry.get("model") and not any(str(entry["model"]).startswith(route["models"]) for route in routes)
            }
        )
        if unrouted:
            raise RuntimeError(
                f"{name} has no subscription route for {', '.join(unrouted)}. "
                f"Routed prefixes: {', '.join(sorted({route['models'] for route in routes}))}. "
                "Choose a model with a routed prefix, or declare an [[auth.routes]] entry for an intended new route; "
                "subscription selection will not silently change billing routes"
            )
        selected = [
            route
            for route in routes
            if any(str(entry.get("model", "")).startswith(route["models"]) for entry in roles.values())
        ]
        if not selected:
            return None
        self.check_forbidden_environment(env)
        self.warm_checks(workspace, env=env)
        auth_command, auth_options = self._auth_check(workspace, env)
        timeout_seconds = auth_options["timeout"]
        try:
            # Asked once more when it overruns its bound under load, instead of pausing the run (#3313).
            result = env_prep.preflight_listing(auth_command, self._preflight_environment(env), **auth_options)
        except subprocess.TimeoutExpired:
            raise RuntimeError(
                f"cannot verify {name} login; auth listing timed out after {env_prep.listing_bounds(timeout_seconds)}; "
                "no provider request was launched"
            ) from None
        except OSError:
            raise RuntimeError(
                f"cannot verify {name} login; auth listing could not start; no provider request was launched"
            ) from None
        if result.returncode:
            hint = provider_env.withheld_hint(agent_env.withheld(os.environ)) if env is None else ""
            raise RuntimeError(
                f"cannot verify {name} login; auth listing failed (exit {result.returncode}); "
                "no provider request was launched" + (f". {hint}" if hint else "")
            )
        summary = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", result.stdout + result.stderr)
        for route in selected:
            if auth_routes.connected(route, summary) is None:
                found = auth_routes.found(route, summary)
                raise RuntimeError(
                    f"{name} {route['models']} models require login mode {auth_routes.describe(route)}; "
                    f"found {found or 'nothing'}"
                )
        return None

    def auth_table(self):
        """The declared billing routes, for discovery (autocode_route_discovery).

        Each route names the model prefix it serves, the login name the tool prints
        (``name``, defaulting to the prefix), how that login bills (``billing``, None
        when the config does not say, or a table by mode) and the pattern plus the
        accepted modes (``expect``) that prove the login is connected
        (``providers.auth_routes``). Tools without ``[auth]`` have no table.
        """
        auth = self._config.get("auth") or {}
        routes = auth.get("routes") or []
        return {
            "name": self._config["name"],
            "command": auth.get("command"),
            "timeout_seconds": auth.get("timeout_seconds", 15),
            "routes": [dict(route, name=route.get("name") or route["models"]) for route in routes],
        }

    def preflight_environment(self, env=None):
        """The environment this provider's checks run with; route discovery reads the same one."""
        return self._preflight_environment(env)

    def _preflight_environment(self, env):
        # Explicit environments are an intentional facade API. App-owned callers
        # supply their already prepared mapping; implicit checks match agent launch.
        snapshot = env_prep.snapshot_environment(env)
        return agent_env.scrubbed(snapshot) if env is None else snapshot

    def check_forbidden_environment(self, env=None):
        """Refuse billing overrides before an app projects the provider environment."""
        auth = self._config.get("auth") or {}
        forbidden = [key for key in auth.get("forbid_env", []) if key in env_prep.combined_environment(env)]
        if forbidden:
            raise RuntimeError(
                f"{', '.join(forbidden)} is set; {self.NAME} subscription selection will not silently change billing routes"
            )

    def launch(
        self,
        role,
        workspace,
        run_dir,
        session,
        model,
        effort,
        allow_write,
        *,
        planning=False,
        report=None,
        schema=None,
        prompt_file=None,
        sandbox=None,
        env=None,
    ):
        if sandbox is None:
            sandbox = "workspace-write" if allow_write and not planning else "read-only"
        values = {
            "model": model or "",
            "effort": effort or "",
            "workspace": str(workspace),
            "report": str(report or ""),
            "schema": str(schema or ""),
            "prompt_file": str(prompt_file or ""),
            "run_dir": str(run_dir),
            "role": role,
            "sandbox": sandbox,
        }
        command = []
        for part in self._config["command"]:
            if part == codex_sandbox.TOKEN:
                command.extend(codex_sandbox.arguments(sandbox, workspace, run_dir, report))
            elif not values["effort"] and part == 'model_reasoning_effort="{effort}"':
                # The config assignment and its switch are one optional argument pair.
                if command and command[-1] in ("-c", "--config"):
                    command.pop()
            elif not values["effort"] and part in ("--variant", "{effort}"):
                # A route with no reasoning level omits the variant arguments rather
                # than passing an empty --variant "" (#1426 step 5): the model then
                # uses its own default level.
                continue
            else:
                command.append(self._fill(part, values))
        if session and self.SUPPORTS_SESSIONS:
            command += [
                self._fill(part, {**values, "session": session}, RESUME_PLACEHOLDERS) for part in self._config["resume"]
            ]
        return (
            command,
            self._preflight_environment(env),
            {"provider": self._config["name"], "sandbox": sandbox, "report": str(report or "")},
        )

    def prompt_for_schema(self, prompt, schema, events, *, sandbox=None):
        if self.OUTPUT == "opencode_events":
            return _opencode_events.prompt_for_schema(prompt, schema, events, sandbox=sandbox)
        prompt = tool_handoff.with_capture_command(prompt)
        read_only = sandbox == "read-only"
        properties = schema.get("properties", {}) if isinstance(schema, dict) else {}
        needs_capture = not read_only or any(
            name in properties for name in ("checks", "criterion_results", "commands_run", "evidence_refs")
        )
        report = str(Path(events).with_suffix(".json"))
        # Codex persists the final message when -o/{report} is in the argv (or
        # when the codex_artifacts adapter owns sandbox policy). In a read-only
        # sandbox, never instruct the stage to write a report file or scratch
        # directory that the sandbox forbids (#4309).
        final_message = self._config.get(
            "sandbox_adapter"
        ) == codex_sandbox.ADAPTER or codex_sandbox.persists_final_message(self._config.get("command") or [])
        forbid_tool_write = final_message or (read_only and codex_sandbox.uses_readonly_sandbox(self._config))
        if final_message:
            persistence = (
                prompts.get("fragments/provider-command/prompt-for-schema-04.md")
                + report
                + prompts.get("fragments/provider-command/prompt-for-schema-02.md")
            )
            if read_only:
                persistence += (
                    "Do not write the report to a file, create scratch files, "
                    "or use any file-write or patch tool in this read-only stage.\n"
                )
        elif forbid_tool_write:
            persistence = (
                "Return exactly one JSON object as your final response. "
                "Do not write the report to a file, create scratch files, "
                "or use any file-write or patch tool in this read-only stage. "
                "Never mention this report file, its delivery, the sandbox or a refused write in assistant_reply "
                "or any other text meant for the person.\n"
            )
        else:
            persistence = prompts.get("fragments/provider-command/prompt-for-schema.md") + report + "\n"
            scratch = str(Path(report).with_suffix("")) + "-report-scratch"
            persistence += (
                prompts.get("fragments/provider-command/prompt-for-schema-05.md")
                + scratch
                + prompts.get("fragments/provider-command/prompt-for-schema-03.md")
            )
        capture_note = (
            prompts.get("fragments/provider-command/prompt-for-schema-06.md")
            if needs_capture
            else "Do not wrap it in explanation. The runner reads that file and validates every required field.\n"
        )
        instructions = (
            "\nTOOL OUTPUT CONTRACT\n"
            + persistence
            + capture_note
            + json.dumps(changed_code_review.prompt_order(schema), separators=(",", ":"))
            + "\n"
        )
        if not forbid_tool_write:
            # Keep delivery explicit after the schema, immediately before task
            # data. The handoff must remain a pure JSON object with its bytes
            # intact for the capture helper and provider adapters.
            instructions += (
                "\nFINAL REPORT DELIVERY\n"
                + persistence
                + "Use a permitted tool to write that JSON file before finishing. "
                "A chat response alone does not deliver the report. Follow the schema in TOOL OUTPUT CONTRACT. "
                "Never mention this report file, its delivery, the sandbox or a refused write in assistant_reply "
                "or any other text meant for the person; if a write is refused, still end with the same JSON "
                "object as your final message.\n"
            )
        return prompt.replace("\nCURRENT HANDOFF DATA\n", instructions + "\nCURRENT HANDOFF DATA\n", 1)

    def final_report(self, path, *, recover_wrapped=False, response_path=None):
        if self.OUTPUT == "opencode_events":
            return _opencode_events.final_report(
                path, recover_wrapped=recover_wrapped, response_path=response_path, label=self.LABEL
            )
        report_path = Path(path).with_suffix(".json")
        try:
            text = report_path.read_text()
            if response_path is not None:
                Path(response_path).write_text(text)
            value = json.loads(text)
        except (OSError, json.JSONDecodeError) as error:
            raise RuntimeError(f"Tool did not write a JSON report at {report_path}: {error}") from error
        if not isinstance(value, dict):
            raise RuntimeError(f"Tool report at {report_path} must be one JSON object")
        return value

    def raw_events(self, path):
        if self.OUTPUT == "opencode_events":
            return _opencode_events.raw_events(path)
        rows = []
        file = Path(path)
        if not file.exists():
            return rows
        for line in file.read_text(errors="replace").splitlines():
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                rows.append(value)
        return rows

    def normalized_events(self, rows):
        if self.OUTPUT == "opencode_events":
            return _opencode_events.normalized_events(rows)
        return [row for row in rows if isinstance(row, dict)]

    def _available_models(self, workspace, env=None, *, fresh: bool = False):
        listed = self._config.get("models")
        if listed is not None:
            return set(listed)
        command, options = self._models_check(workspace, env)
        if not command:
            return None
        self.warm_checks(workspace, env=env)
        try:
            # Asked once more when it overruns its bound under load (#3313).
            result = env_prep.preflight_listing(
                command, self._preflight_environment(env), **options, **({"fresh": True} if fresh else {})
            )
        except subprocess.TimeoutExpired as error:
            message = (
                f"{self._config['name']} model listing timed out after {env_prep.listing_bounds(30)}; "
                "no agent was launched"
            )
            if self.NAME == "kilocode" and command == ["kilo", "models"]:
                try:
                    config_sha256 = hashlib.sha256(self._path.read_bytes()).hexdigest()
                except OSError:
                    config_sha256 = None
                # The preflight runner settled each timed-out attempt before retrying.
                # No stage request has been constructed or launched by this check.
                raise model_listing_failure.ModelListingTimeout(
                    message, workspace=workspace, config_sha256=config_sha256
                ) from error
            raise RuntimeError(message) from error
        except OSError as error:
            # The models command could not even be spawned (issue #226's failure
            # class): report the honest prelaunch state, never the raw OSError.
            raise RuntimeError(f"Cannot list {self._config['name']} models; no agent was launched") from error
        if result.returncode:
            raise RuntimeError(f"Cannot list {self._config['name']} models; no agent was launched")
        if self._config.get("models_format") == "codex_catalog":
            return codex_catalog(result.stdout, self._config["name"])
        return {
            line.split()[0]
            for line in (line.strip() for line in result.stdout.splitlines())
            if line and not line.startswith("#")
        }

    @staticmethod
    def _fill(part, values, allowed=PLACEHOLDERS):
        part = _mask_literal_braces(part)

        def replace(match):
            key = match.group(1)
            if key not in allowed:
                raise ValueError(f"unknown command placeholder {{{key}}}")
            return values[key]

        return _restore_literal_braces(_PLACEHOLDER.sub(replace, part))


def user_config_path(name: str) -> Path:
    root = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
    return root / "autocode" / "providers" / f"{name}.toml"


def bundled_config_path(name: str) -> Path:
    return Path(__file__).resolve().parent / "configs" / f"{name}.toml"


def locate(name: str) -> Path:
    """User config wins. Bundled examples are the fallback. Project trees are never searched."""
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ValueError("provider names use lowercase letters, digits, and underscores")
    user = user_config_path(name)
    if user.is_file():
        return user
    bundled = bundled_config_path(name)
    if bundled.is_file():
        return bundled
    raise RuntimeError(f"no provider config for {name!r}; create ~/.config/autocode/providers/{name}.toml")


def load(name: str) -> CommandProvider:
    path = locate(name)
    try:
        config = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"provider config {path} is not valid TOML: {error}") from error
    _validate(name, config)
    return CommandProvider(config, path)


def _validate(name: str, config: dict) -> None:
    if not isinstance(config, dict):
        raise ValueError("provider config must be a TOML table")
    if config.get("name") != name:
        raise ValueError(f"provider config name must be {name!r}")
    command = config.get("command")
    if not isinstance(command, list) or not command or not all(isinstance(part, str) for part in command):
        raise ValueError("provider command must be a non-empty array of strings")
    _validate_template(command, PLACEHOLDERS)
    output = config.get("output", "report_file")
    if output not in OUTPUTS:
        raise ValueError("provider output must be report_file or opencode_events")
    resume = config.get("resume")
    if resume is not None:
        if output != "opencode_events":
            raise ValueError('resume requires output = "opencode_events"')
        if not isinstance(resume, list) or not resume or not all(isinstance(part, str) for part in resume):
            raise ValueError("resume must be a non-empty array of strings")
        _validate_template(resume, RESUME_PLACEHOLDERS)
        if not any("{session}" in _mask_literal_braces(part) for part in resume):
            raise ValueError("resume requires {session}")
    elif output == "opencode_events":
        raise ValueError('output = "opencode_events" requires a resume template such as ["--session", "{session}"]')
    prompt = config.get("prompt", "stdin")
    if prompt not in ("stdin", "file"):
        raise ValueError("provider prompt must be stdin or file")
    if prompt == "file" and not any("{prompt_file}" in _mask_literal_braces(part) for part in command):
        raise ValueError('prompt = "file" requires {prompt_file} in the command')
    roles = config.get("roles")
    if not isinstance(roles, dict):
        raise ValueError("provider config requires a [roles] table")
    roles = config["roles"] = names.renamed_routes(roles, "provider config [roles]")
    missing = [role for role in REQUIRED_ROLES if role not in roles]
    if missing:
        raise ValueError("provider config is missing roles: " + ", ".join(missing))
    for role, spec in roles.items():
        if role not in REQUIRED_ROLES and role not in OPTIONAL_ROLES:
            raise ValueError(f"unknown provider role {role!r}")
        if not isinstance(spec, dict):
            raise ValueError(f"role {role} must be a table with model and effort")
        model = spec.get("model")
        effort = spec.get("effort")
        if not isinstance(model, str) or not model.strip() or any(char.isspace() for char in model):
            raise ValueError(f"role {role} needs a model name")
        if not isinstance(effort, str):
            raise ValueError(f"role {role} needs an effort string")
        if "light_effort" in spec and not isinstance(spec["light_effort"], str):
            raise ValueError(f"role {role} needs a light_effort string")
    for key in ("models", "models_command", "version_command"):
        if key not in config:
            continue
        value = config[key]
        if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
            raise ValueError(f"{key} must be an array of non-empty strings")
    if "models" in config and not config["models"]:
        raise ValueError("models must list at least one model")
    if config.get("models_format", "lines") not in MODELS_FORMATS:
        raise ValueError("models_format must be one of " + ", ".join(MODELS_FORMATS))
    label = config.get("label")
    if label is not None and (not isinstance(label, str) or not label.strip()):
        raise ValueError("label must be a non-empty string")
    codex_sandbox.validate(config)
    if "connection" in config:
        _validate_connection(config["connection"])
    if "auth" in config:
        _validate_auth(config["auth"])
    if "builder_retry" in config:
        _validate_builder_retry(config)


BUILDER_RETRY_KEYS = ("strong_model", "checker_model", "strong_effort")
# How models_command prints its models: one per line (the default), or Codex's own catalog as JSON.
MODELS_FORMATS = ("lines", "codex_catalog")


def codex_catalog(text, name="codex") -> set[str]:
    """The models ``codex debug models`` lists: each entry's ``slug``, leaving out the ones Codex hides.

    Codex prints its own catalog, so a model it adds is offered and one it retires is refused without
    AutoCode keeping a list of its own (owner decision 2026-12-02). Anything else is refused as unreadable.
    """
    try:
        entries = json.loads(text).get("models")
    except (ValueError, AttributeError):
        entries = None
    if not isinstance(entries, list):
        raise RuntimeError(f"Cannot read the {name} model catalog; no agent was launched")
    return {
        entry["slug"]
        for entry in entries
        if isinstance(entry, dict)
        and isinstance(entry.get("slug"), str)
        and entry["slug"].strip()
        and entry.get("visibility") != "hide"
    }


def _validate_builder_retry(config) -> None:
    """The Builder's stronger attempt must be another model the tool serves, and checking it must not be."""
    table = config["builder_retry"]
    if not isinstance(table, dict):
        raise ValueError("[builder_retry] must be a table")
    unknown = sorted(set(table) - set(BUILDER_RETRY_KEYS))
    if unknown:
        raise ValueError(
            "[builder_retry] accepts only " + ", ".join(BUILDER_RETRY_KEYS) + "; not " + ", ".join(unknown)
        )
    for key in ("strong_model", "checker_model"):
        value = table.get(key)
        if not isinstance(value, str) or not value.strip() or any(char.isspace() for char in value):
            raise ValueError(f"[builder_retry] {key} needs a model name")
        if "models" in config and value not in config["models"]:
            raise ValueError(f"[builder_retry] {key} {value} is not in models")
    if "strong_effort" in table and (not isinstance(table["strong_effort"], str) or not table["strong_effort"].strip()):
        raise ValueError("[builder_retry] strong_effort must be a non-empty string")
    if table["strong_model"] == config["roles"]["builder"]["model"]:
        raise ValueError("[builder_retry] strong_model is the Builder's own model; name a stronger one")
    # The rule a new run's retry policy applies (autocode_builder_policy.configured), refused here at load.
    if verifier_independence.may_share(table["strong_model"], table["checker_model"]):
        raise ValueError(
            "[builder_retry] checker_model is strong_model or shares its model family, "
            "so the stronger attempt would be checked by its own model"
        )


def _validate_connection(connection) -> None:
    if not isinstance(connection, dict) or set(connection) - {"login_command", "status_command"}:
        raise ValueError("[connection] accepts only login_command and status_command")
    for key, value in connection.items():
        if (
            not isinstance(value, list)
            or not value
            or not all(isinstance(part, str) and part.strip() for part in value)
        ):
            raise ValueError(f"[connection] {key} must be a non-empty argument array")


def _validate_auth(auth) -> None:
    if not isinstance(auth, dict):
        raise ValueError("[auth] must be a table")
    command = auth.get("command")
    if (
        not isinstance(command, list)
        or not command
        or not all(isinstance(part, str) and part.strip() for part in command)
    ):
        raise ValueError("[auth] command must be a non-empty array of strings")
    timeout_seconds = auth.get("timeout_seconds", 15)
    if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 60:
        raise ValueError("[auth] timeout_seconds must be an integer from 1 to 60")
    forbid = auth.get("forbid_env", [])
    if not isinstance(forbid, list) or not all(isinstance(item, str) and item.strip() for item in forbid):
        raise ValueError("[auth] forbid_env must be an array of environment variable names")
    routes = auth.get("routes")
    if not isinstance(routes, list) or not routes:
        raise ValueError("[auth] routes must list at least one route")
    for route in routes:
        if not isinstance(route, dict):
            raise ValueError("[auth] routes entries must be tables")
        prefix = route.get("models")
        pattern = route.get("pattern")
        if not isinstance(prefix, str) or not prefix.strip():
            raise ValueError("[auth] route models must be a non-empty prefix")
        if not isinstance(pattern, str):
            raise ValueError("[auth] route pattern must be a regular expression")
        try:
            compiled = re.compile(pattern)
        except re.error as error:
            raise ValueError(f"[auth] route pattern is not a valid regular expression: {error}") from error
        if compiled.groups != 1:
            raise ValueError("[auth] route pattern must have exactly one capture group")
        problems = auth_routes.problems(route)
        if problems:
            raise ValueError(problems[0])
        if route.get("name") is not None and (not isinstance(route["name"], str) or not route["name"].strip()):
            raise ValueError("[auth] route name must be a non-empty string when set")


def _validate_template(parts, allowed) -> None:
    for part in parts:
        masked = _mask_literal_braces(part)
        if "sandbox_args" in _PLACEHOLDER.findall(masked) and part != codex_sandbox.TOKEN:
            raise ValueError("{sandbox_args} must be a standalone command argument")
        unknown = set(_PLACEHOLDER.findall(masked)) - allowed
        if unknown:
            raise ValueError("unknown command placeholder " + ", ".join("{" + item + "}" for item in sorted(unknown)))
        if "{" in _PLACEHOLDER.sub("", masked) or "}" in _PLACEHOLDER.sub("", masked):
            raise ValueError("command placeholders must look like {model}; other braces are not allowed")


def _mask_literal_braces(part: str) -> str:
    return part.replace("{{", _LITERAL_OPEN).replace("}}", _LITERAL_CLOSE)


def _restore_literal_braces(part: str) -> str:
    return part.replace(_LITERAL_OPEN, "{").replace(_LITERAL_CLOSE, "}")
