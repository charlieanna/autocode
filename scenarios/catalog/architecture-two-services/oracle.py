"""Structural and semantic checks for the two-service link-shortener design.

Validates components, service IDs, ports, runtime wiring, declared dependencies,
contract ownership, dependency trace edges, contract schemas, smoke sequence and
the design-only workspace restriction. See brief.md for the required shape.
"""

from __future__ import annotations

import re

from harness.oracle import Check, load_json

REQUIREMENTS = frozenset({"R1", "R2", "R3", "R4"})
EXPECTED_PORTS = {"link-service": 8000, "analytics-service": 8001}
EXPECTED_RUNTIME_DEPS = {"link-service": [], "analytics-service": ["link-service"]}
EXPECTED_SERVICES = frozenset(EXPECTED_PORTS)
EXPECTED_EDGES = frozenset({("analytics-service", "link-service")})
CLICK_EVENT_FIELDS = {"code": ("string",), "destination": ("string",), "timestamp": ("string", "integer", "number")}
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]{0,63}")
VAR_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
PLACEHOLDER = re.compile(r"\{\{([a-z][a-z0-9_]{0,31})\}\}")
MAX_ENV = 32
MAX_ENV_TEXT = 1000
MAX_STEP_NAME = 80
SERVICE_RUNTIME_KEYS = frozenset({"kind", "port", "start", "dockerfile", "health", "runtime_depends_on", "env"})
SMOKE_STEP_KEYS = frozenset({"name", "service", "method", "path", "body", "expect_status", "expect_json", "capture"})
SMOKE_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
_JSON_TYPES = {
    type(None): "null",
    bool: "boolean",
    int: "number",
    float: "number",
    str: "string",
    list: "array",
    dict: "object",
}


def _json_type(value) -> str:
    return _JSON_TYPES.get(type(value), type(value).__name__)


def _str_list(value, label: str, *, allow_empty: bool = True) -> tuple[list[str] | None, str]:
    if not isinstance(value, list):
        return None, f"{label} must be an array (got {_json_type(value)})"
    if not allow_empty and not value:
        return None, f"{label} must be a non-empty array"
    items: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item or item != item.strip():
            got = repr(item) if isinstance(item, str) else _json_type(item)
            return None, f"{label}[{index}] must be a non-empty string without surrounding whitespace (got {got})"
        if item in seen:
            return None, f"{label} contains duplicate {item!r}"
        seen.add(item)
        items.append(item)
    return items, ""


def _placeholder_error(value, label: str, captured: set[str] | None = None) -> str:
    if isinstance(value, str):
        if captured is None:
            return f"{label} must not contain '{{{{' (got {value!r})" if "{{" in value else ""
        if "{{" in PLACEHOLDER.sub("", value):
            return f"{label} contains malformed placeholder (got {value!r})"
        missing = [name for name in PLACEHOLDER.findall(value) if name not in captured]
        if missing:
            return f"{label} references uncaptured variable(s): {missing}"
        return ""
    if isinstance(value, list):
        for item in value:
            if err := _placeholder_error(item, label, captured):
                return err
    elif isinstance(value, dict):
        for key, item in value.items():
            if err := _placeholder_error(key, f"{label} key", None) or _placeholder_error(item, label, captured):
                return err
    return ""


def _validate_smoke(path) -> tuple[bool, str]:
    smoke, error = load_json(path)
    if error:
        return False, error
    if not isinstance(smoke, dict):
        return False, f"smoke.json must be a JSON object (got {_json_type(smoke)})"
    if set(smoke) != {"version", "steps"}:
        return False, f"smoke.json must have exact keys ['steps', 'version'] (got {sorted(smoke)})"
    version = smoke.get("version")
    if type(version) is not int or version != 1:
        return False, f"smoke.json version must be integer 1 (got {version!r} ({_json_type(version)}))"
    steps = smoke.get("steps")
    if not isinstance(steps, list):
        return False, f"smoke.json steps must be an array of 1..30 objects (got {_json_type(steps)})"
    if not (1 <= len(steps) <= 30):
        return False, f"smoke.json steps must contain 1..30 objects (got {len(steps)})"

    seen_names: set[str] = set()
    captured: set[str] = set()
    for index, step in enumerate(steps, 1):
        if not isinstance(step, dict):
            return False, f"smoke step {index} must be a JSON object (got {_json_type(step)})"
        unknown = sorted(set(step) - SMOKE_STEP_KEYS)
        if unknown:
            return False, f"smoke step {index} has unknown keys {unknown}"
        name = step.get("name", f"step {index}")
        if not isinstance(name, str) or not name.strip() or len(name) > MAX_STEP_NAME or not name.isprintable():
            got = repr(name) if isinstance(name, str) else _json_type(name)
            return False, f"smoke step {index} name must be 1..{MAX_STEP_NAME} printable chars on one line (got {got})"
        if err := _placeholder_error(name, f"smoke step {index} name"):
            return False, err
        if name in seen_names:
            return False, f"smoke step {index} duplicates name {name!r}"
        seen_names.add(name)
        service = step.get("service")
        if not isinstance(service, str) or service not in EXPECTED_SERVICES:
            return False, f"smoke step {index} service must be one of {sorted(EXPECTED_SERVICES)} (got {service!r})"
        method = step.get("method")
        if not isinstance(method, str) or method not in SMOKE_METHODS:
            return False, f"smoke step {index} method must be one of {sorted(SMOKE_METHODS)} (got {method!r})"
        step_path = step.get("path")
        if (
            not isinstance(step_path, str)
            or not step_path.startswith("/")
            or len(step_path) > 300
            or not step_path.isascii()
            or not step_path.isprintable()
            or any(ch.isspace() for ch in step_path)
            or "://" in step_path
            or "@" in step_path
        ):
            return (
                False,
                f"smoke step {index} path must be a printable ASCII URL path starting with '/' "
                f"(no spaces, '://' or '@'; got {step_path!r})",
            )
        if err := _placeholder_error(step_path, f"smoke step {index} path", captured):
            return False, err
        status = step.get("expect_status")
        if type(status) is not int or not (100 <= status <= 599):
            return False, f"smoke step {index} expect_status must be an HTTP status integer (got {status!r})"
        if "body" in step:
            if method in {"GET", "DELETE"}:
                return False, f"smoke step {index} ({method}) must not include a body"
            if err := _placeholder_error(step["body"], f"smoke step {index} body", captured):
                return False, err
        if "expect_json" in step and (
            err := _placeholder_error(step["expect_json"], f"smoke step {index} expect_json")
        ):
            return False, err
        if "capture" in step:
            cap = step["capture"]
            if not isinstance(cap, dict):
                return False, f"smoke step {index} capture must be a JSON object (got {_json_type(cap)})"
            for var, resp_key in cap.items():
                if not isinstance(var, str) or not VAR_NAME.fullmatch(var):
                    return False, f"smoke step {index} capture variable {var!r} must match [a-z][a-z0-9_]{{0,31}}"
                if not isinstance(resp_key, str) or not resp_key:
                    return False, f"smoke step {index} capture[{var!r}] must be a non-empty response key string"
                if var in captured:
                    return False, f"smoke step {index} duplicates captured variable {var!r}"
            captured.update(cap)

    def is_redirect(s: dict) -> bool:
        return (s["service"], s["method"], s["path"], s["expect_status"]) == ("link-service", "GET", "/r/demo", 302)

    stages = (
        (
            "create link (POST /links -> 201 for demo)",
            lambda s: (
                (s["service"], s["method"], s["path"], s["expect_status"]) == ("link-service", "POST", "/links", 201)
                and isinstance(s.get("body"), dict)
                and s["body"] == {"code": "demo", "destination": "https://example.test/destination"}
            ),
        ),
        ("redirect link (GET /r/demo -> 302)", is_redirect),
        (
            "collect clicks (POST /collect {} -> 200)",
            lambda s: (
                (s["service"], s["method"], s["path"], s["expect_status"])
                == ("analytics-service", "POST", "/collect", 200)
                and isinstance(s.get("body"), dict)
                and s["body"] == {}
            ),
        ),
        (
            "verify one-click stats (GET /stats?code=demo -> 200 with clicks=1)",
            lambda s: (
                (s["service"], s["method"], s["path"], s["expect_status"])
                == ("analytics-service", "GET", "/stats?code=demo", 200)
                and isinstance(s.get("expect_json"), dict)
                and set(s["expect_json"]) <= {"code", "clicks"}
                and ("code" not in s["expect_json"] or s["expect_json"]["code"] == "demo")
                and type(s["expect_json"].get("clicks")) is int
                and s["expect_json"]["clicks"] == 1
            ),
        ),
    )
    matched: list[int] = []
    cursor = 0
    for label, predicate in stages:
        found = next((i for i in range(cursor, len(steps)) if predicate(steps[i])), None)
        if found is None:
            if any(predicate(step) for step in steps[:cursor]):
                return False, f"smoke step out of order: {label} must follow earlier stages"
            return False, f"smoke sequence missing required step: {label}"
        matched.append(found)
        cursor = found + 1

    create_idx, _, _, stats_idx = matched
    redirects_before_stats = [i for i in range(stats_idx) if is_redirect(steps[i])]
    if any(i < create_idx for i in redirects_before_stats):
        return False, "smoke step out of order: redirect occurs before link creation"
    if len(redirects_before_stats) != 1:
        return (
            False,
            f"expected exactly 1 redirect of demo before one-click stats (found {len(redirects_before_stats)})",
        )
    return True, ""


def _validate_contract_schema(path, name: str) -> tuple[bool, str]:
    schema, error = load_json(path)
    if error:
        return False, error
    if not isinstance(schema, dict):
        return False, f"contract schema must be a JSON object (got {_json_type(schema)})"
    if schema.get("type") != "object":
        return False, f"contract schema type must be 'object' (got {schema.get('type')!r})"
    props = schema.get("properties")
    if not isinstance(props, dict):
        return False, f"contract schema properties must be a non-empty JSON object (got {_json_type(props)})"
    if not props:
        return False, "contract schema properties must be a non-empty JSON object (got empty object)"
    bad_props = [f"{k!r} ({_json_type(v)})" for k, v in props.items() if not isinstance(v, dict)]
    if bad_props:
        return False, "contract schema properties must map field names to JSON Schema objects: " + ", ".join(bad_props)
    for field, spec in [("contract", schema), *props.items()]:
        if "additionalProperties" in spec and not isinstance(spec["additionalProperties"], (bool, dict)):
            return False, f"{field}.additionalProperties must be a boolean or a schema"
        for unit in ("Length", "Items", "Properties"):
            lower, upper = "min" + unit, "max" + unit
            for key in (lower, upper):
                bound = spec.get(key, 0)
                if not (type(bound) is int or isinstance(bound, float) and bound.is_integer()) or bound < 0:
                    return False, f"{field}.{key} must be a nonnegative integer"
            if lower in spec and upper in spec and spec[lower] > spec[upper]:
                return False, f"{field}.{lower} exceeds {upper}"
    req, err = _str_list(schema.get("required"), "required", allow_empty=False)
    if err:
        return False, err
    assert req is not None
    undeclared = sorted(set(req) - set(props))
    if undeclared:
        return False, f"required fields not declared in properties: {undeclared}"
    if name == "click_event":
        missing_props = [field for field in CLICK_EVENT_FIELDS if field not in props]
        if missing_props:
            return False, f"click_event schema missing properties: {missing_props}"
        bad_types = [
            f"{field} must be {' or '.join(types)} (got {props[field].get('type')!r})"
            for field, types in CLICK_EVENT_FIELDS.items()
            if props[field].get("type") not in types
        ]
        if bad_types:
            return False, "click_event: " + ", ".join(bad_types)
        missing_req = [field for field in CLICK_EVENT_FIELDS if field not in req]
        if missing_req:
            return False, f"click_event schema required must include: {missing_req}"
    return True, ""


def check(project, scenario):
    components, error = load_json(project / "architecture" / "components.json")
    comp_error = error
    if not comp_error and not isinstance(components, list):
        comp_error = f"components.json must be a non-empty JSON array (got {_json_type(components)})"
    elif not comp_error and not components:
        comp_error = "components.json must be a non-empty JSON array (got empty array)"
    elif not comp_error:
        non_objects = [
            f"index {i} ({_json_type(row)})" for i, row in enumerate(components) if not isinstance(row, dict)
        ]
        if non_objects:
            comp_error = "every entry in components.json must be a JSON object; bad entries: " + ", ".join(non_objects)
    if comp_error:
        return [Check("components_json_present_and_valid", False, comp_error)]

    checks = [Check("components_json_present_and_valid", True, "")]

    by_id: dict[str, dict] = {}
    id_errors: list[str] = []
    for index, row in enumerate(components):
        cid = row.get("id")
        if not isinstance(cid, str) or not cid.strip() or cid != cid.strip():
            got = repr(cid) if isinstance(cid, str) else _json_type(cid)
            id_errors.append(f"entry {index} id must be a non-empty string without surrounding whitespace (got {got})")
        elif cid in by_id:
            id_errors.append(f"duplicate id {cid!r}")
        else:
            by_id[cid] = row
    checks.append(Check("component_ids_unique_and_nonempty", not id_errors, "; ".join(id_errors)))

    missing_ids = sorted(EXPECTED_SERVICES - set(by_id))
    extra_ids = sorted(set(by_id) - EXPECTED_SERVICES)
    service_id_parts = [
        *(f"missing: {missing_ids}" for _ in (1,) if missing_ids),
        *(f"unexpected: {extra_ids}" for _ in (1,) if extra_ids),
    ]
    checks.append(
        Check(
            "required_service_ids",
            not id_errors and set(by_id) == EXPECTED_SERVICES,
            "; ".join(service_id_parts) or "; ".join(id_errors),
        )
    )

    bad_descriptions = [
        f"{cid!r} ({_json_type(row.get('description'))})"
        for cid, row in by_id.items()
        if not isinstance(row.get("description"), str) or not row["description"].strip()
    ]
    checks.append(
        Check(
            "component_descriptions_nonempty",
            not bad_descriptions,
            "missing or invalid description on: " + ", ".join(bad_descriptions) if bad_descriptions else "",
        )
    )

    req_errors: list[str] = []
    covered: set[str] = set()
    for cid, row in by_id.items():
        reqs, err = _str_list(row.get("requirements"), f"{cid}.requirements", allow_empty=False)
        if err:
            req_errors.append(err)
        else:
            assert reqs is not None
            covered.update(reqs)
    missing_reqs = sorted(REQUIREMENTS - covered)
    if missing_reqs:
        req_errors.append(f"missing requirements: {missing_reqs}")
    checks.append(Check("every_requirement_covered_by_a_component", not req_errors, "; ".join(req_errors)))

    dep_errors: list[str] = []
    depends_on: dict[str, list[str]] = {}
    for cid, row in by_id.items():
        deps, err = _str_list(row.get("depends_on"), f"{cid}.depends_on")
        if err:
            dep_errors.append(err)
            continue
        assert deps is not None
        depends_on[cid] = deps
        for dep in deps:
            if dep == cid:
                dep_errors.append(f"{cid} cannot depend on itself")
            elif dep not in by_id:
                dep_errors.append(f"{cid} depends_on unknown component {dep!r}")
    checks.append(Check("depends_on_references_known_components", not dep_errors, "; ".join(dep_errors)))

    contract_field_errors: list[str] = []
    published: dict[str, str] = {}
    consumes_by_id: dict[str, list[str]] = {}
    duplicate_publishers: list[str] = []
    for cid, row in by_id.items():
        pub, err = _str_list(row.get("publishes_contracts"), f"{cid}.publishes_contracts")
        if err:
            contract_field_errors.append(err)
        else:
            assert pub is not None
            for name in pub:
                if not SAFE_NAME.fullmatch(name) or ".." in name:
                    contract_field_errors.append(f"{cid}.publishes_contracts has unsafe contract name {name!r}")
                elif name in published:
                    duplicate_publishers.append(f"{name!r} published by both {published[name]!r} and {cid!r}")
                else:
                    published[name] = cid

        cons, err = _str_list(row.get("consumes_contracts"), f"{cid}.consumes_contracts")
        if err:
            contract_field_errors.append(err)
        else:
            assert cons is not None
            valid_cons: list[str] = []
            for name in cons:
                if not SAFE_NAME.fullmatch(name) or ".." in name:
                    contract_field_errors.append(f"{cid}.consumes_contracts has unsafe contract name {name!r}")
                else:
                    valid_cons.append(name)
            consumes_by_id[cid] = valid_cons

    missing_publishers = [
        f"{cid} consumes unpublished contract {name!r}"
        if name not in published
        else f"{cid} consumes its own contract {name!r}"
        for cid, names in consumes_by_id.items()
        for name in names
        if name not in published or published[name] == cid
    ]
    consumed_errors = [*contract_field_errors, *missing_publishers]
    checks.append(Check("every_consumed_contract_is_published", not consumed_errors, "; ".join(consumed_errors)))

    ownership_errors = [*contract_field_errors, *duplicate_publishers]
    if published.get("click_event") != "link-service":
        ownership_errors.append(
            f"click_event must be published by 'link-service' (got {published.get('click_event')!r})"
        )
    if "click_event" not in consumes_by_id.get("analytics-service", []):
        ownership_errors.append("'analytics-service' must consume 'click_event'")
    if "click_event" in consumes_by_id.get("link-service", []):
        ownership_errors.append("'link-service' must not consume 'click_event'")
    checks.append(Check("contract_ownership", not ownership_errors, "; ".join(ownership_errors)))

    declared_edges = {(cid, dep) for cid, deps in depends_on.items() for dep in deps}
    contract_edges = {
        (cid, published[name])
        for cid, names in consumes_by_id.items()
        for name in names
        if name in published and published[name] != cid
    }
    dep_match_errors = [*dep_errors, *contract_field_errors]
    if declared_edges != contract_edges:
        dep_match_errors.append(
            f"depends_on edges {sorted(declared_edges)} do not match contract edges {sorted(contract_edges)}"
        )
    if declared_edges != EXPECTED_EDGES:
        dep_match_errors.append(f"expected dependency edges {sorted(EXPECTED_EDGES)}, got {sorted(declared_edges)}")
    checks.append(Check("depends_on_matches_contracts", not dep_match_errors, "; ".join(dep_match_errors)))

    trace, error = load_json(project / "architecture" / "dependency_trace.json")
    trace_errors: list[str] = []
    edges: set[tuple[str, str]] = set()
    if error:
        trace_errors.append(error)
    elif not isinstance(trace, dict):
        trace_errors.append(f"dependency_trace.json must be a JSON object (got {_json_type(trace)})")
    elif not isinstance(trace.get("edges"), list):
        trace_errors.append(f"dependency_trace.json 'edges' must be an array (got {_json_type(trace.get('edges'))})")
    else:
        for index, raw_edge in enumerate(trace["edges"]):
            if (
                not isinstance(raw_edge, list)
                or len(raw_edge) != 2
                or not all(isinstance(ep, str) and ep and ep == ep.strip() for ep in raw_edge)
            ):
                trace_errors.append(f"edges[{index}] must be a [consumer_id, provider_id] string pair")
                continue
            pair = (raw_edge[0], raw_edge[1])
            if pair[0] == pair[1]:
                trace_errors.append(f"edges[{index}] cannot be a self-edge {pair!r}")
            elif pair in edges:
                trace_errors.append(f"edges[{index}] duplicates edge {pair!r}")
            else:
                edges.add(pair)
    checks.append(Check("dependency_trace_json_present_and_valid", not trace_errors, "; ".join(trace_errors)))

    edge_match_errors = [*trace_errors]
    dangling = sorted(pair for pair in edges if pair[0] not in by_id or pair[1] not in by_id)
    if dangling:
        edge_match_errors.append(f"dangling edges referencing unknown components: {dangling}")
    if not trace_errors and (edges != contract_edges or edges != declared_edges):
        edge_match_errors.append(
            f"trace edges {sorted(edges)} must match contract edges {sorted(contract_edges)} "
            f"and depends_on edges {sorted(declared_edges)}"
        )
    checks.append(
        Check("dependency_trace_matches_contract_relationships", not edge_match_errors, "; ".join(edge_match_errors))
    )

    all_edges = edges | declared_edges | contract_edges
    cyclic = has_cycle(all_edges)
    checks.append(
        Check(
            "dependency_graph_has_no_cycle",
            not cyclic,
            f"cycle detected in dependency edges: {sorted(all_edges)}" if cyclic else "",
        )
    )

    runtime_present_errors = [
        f"{cid}: runtime must be a JSON object (got {_json_type(row.get('runtime'))})"
        for cid, row in by_id.items()
        if not isinstance(row.get("runtime"), dict)
    ]
    if not by_id:
        runtime_present_errors.append("no valid components")
    checks.append(Check("every_component_has_runtime", not runtime_present_errors, "; ".join(runtime_present_errors)))

    port_errors: list[str] = []
    wiring_errors: list[str] = []
    if id_errors or set(by_id) != EXPECTED_SERVICES:
        msg = "expected services link-service and analytics-service"
        port_errors.append(msg)
        wiring_errors.append(msg)
    else:
        for cid in ("link-service", "analytics-service"):
            # Analytics may call the link API, never its internals. Redirects cannot depend on analytics.
            forbidden = (
                r"analytics\b"
                if cid == "link-service"
                else r"link(?:[- ]service)?(?:'s)?\s+(?:internal\s+)?(?:database|db|tables?|internals?)\b"
            )
            description = by_id[cid].get("description")
            if isinstance(description, str):
                text = description.casefold().replace("’", "'")
                for clause in re.split(r"[,;.]|\b(?:but|however)\b", text):
                    action = re.search(
                        r"\b(?:call|contact|wait|read|writ|quer|access|import|depend)\w*\s+"
                        r"(?:(?:to|on|from|for|the|directly)\s+)*" + forbidden,
                        clause,
                    )
                    if not action or re.search(
                        r"(?:\b(?:no|never|not|cannot|without)|n't)\b", clause[: action.start()]
                    ):
                        continue
                    if not re.search(
                        r"\b(?:is|are) (?:forbidden|prohibited|disallowed|not allowed)\b", clause[action.end() :]
                    ):
                        wiring_errors.append(f"{cid}: description violates service isolation: {clause.strip()}")
            rt = by_id[cid].get("runtime")
            if not isinstance(rt, dict):
                msg = f"{cid}: missing runtime object"
                port_errors.append(msg)
                wiring_errors.append(msg)
                continue
            port = rt.get("port")
            expected_port = EXPECTED_PORTS[cid]
            if type(port) is not int or port != expected_port:
                port_errors.append(f"{cid}: expected integer port {expected_port}, got {port!r} ({_json_type(port)})")
            unknown_keys = sorted(set(rt) - SERVICE_RUNTIME_KEYS)
            if unknown_keys:
                wiring_errors.append(f"{cid}: unknown runtime keys {unknown_keys}")
            if "dockerfile" in rt:
                wiring_errors.append(f"{cid}: stdlib service must use start, not dockerfile")
            for key, expected in (("kind", "service"), ("start", "python3 server.py"), ("health", "/health")):
                if rt.get(key) != expected:
                    wiring_errors.append(f"{cid}: runtime.{key} must be {expected!r} (got {rt.get(key)!r})")
            if "runtime_depends_on" in rt:
                rt_deps, err = _str_list(rt.get("runtime_depends_on"), f"{cid}.runtime.runtime_depends_on")
                if err:
                    wiring_errors.append(err)
                elif rt_deps != EXPECTED_RUNTIME_DEPS[cid]:
                    wiring_errors.append(
                        f"{cid}: runtime_depends_on must be {EXPECTED_RUNTIME_DEPS[cid]} (got {rt_deps})"
                    )
            elif EXPECTED_RUNTIME_DEPS[cid]:
                wiring_errors.append(f"{cid}: runtime_depends_on must be {EXPECTED_RUNTIME_DEPS[cid]} (missing)")
            if "env" in rt:
                env = rt["env"]
                if not isinstance(env, dict):
                    wiring_errors.append(f"{cid}: runtime.env must be a JSON object (got {_json_type(env)})")
                elif len(env) > MAX_ENV:
                    wiring_errors.append(f"{cid}: runtime.env has {len(env)} entries (max {MAX_ENV})")
                else:
                    reserved = {"PORT"} | (
                        {"LINK_SERVICE_URL", "LINK_SERVICE_HOST", "LINK_SERVICE_PORT"}
                        if cid == "analytics-service"
                        else set()
                    )
                    for key, val in env.items():
                        if not isinstance(key, str) or not ENV_NAME.fullmatch(key):
                            wiring_errors.append(f"{cid}: invalid runtime.env key {key!r}")
                        elif key in reserved:
                            wiring_errors.append(f"{cid}: runtime.env must not override reserved variable {key!r}")
                        if not isinstance(val, str):
                            wiring_errors.append(
                                f"{cid}: runtime.env[{key!r}] must be a string (got {_json_type(val)})"
                            )
                        elif (
                            len(val) > MAX_ENV_TEXT
                            or "`" in val
                            or "\0" in val
                            or (bool(val) and val.splitlines() != [val])
                            or any("\ud800" <= ch <= "\udfff" for ch in val)
                        ):
                            wiring_errors.append(
                                f"{cid}: runtime.env[{key!r}] must be a single-line string of at most "
                                f"{MAX_ENV_TEXT} chars without backticks, NUL or lone surrogates"
                            )
    checks.append(Check("service_ports", not port_errors, "; ".join(port_errors)))
    checks.append(Check("local_service_runtime_wiring", not wiring_errors, "; ".join(wiring_errors)))

    smoke_ok, smoke_detail = _validate_smoke(project / "architecture" / "smoke.json")
    checks.append(Check("cross_service_smoke", smoke_ok, smoke_detail))

    contracts_dir = project / "architecture" / "contracts"
    for name in sorted(set(published) | {"click_event"}):
        ok, detail = _validate_contract_schema(contracts_dir / f"{name}.schema.json", name)
        checks.append(Check(f"contract_schema[{name}]", ok, detail))

    allowed_files = {
        "README.md",
        "architecture/components.json",
        "architecture/dependency_trace.json",
        "architecture/smoke.json",
        *(f"architecture/contracts/{name}.schema.json" for name in published),
    }
    extra = sorted(
        rel.as_posix()
        for p in project.rglob("*")
        if p.is_file() or p.is_symlink()
        for rel in (p.relative_to(project),)
        if rel.parts[0] not in {".git", ".autocode"} and rel.as_posix() not in allowed_files
    )
    checks.append(Check("no_application_code_delivered", not extra, f"unexpected files: {extra}" if extra else ""))
    return checks


def has_cycle(edges):
    graph = {}
    for a, b in edges:
        graph.setdefault(a, set()).add(b)
    visiting, visited = set(), set()

    def visit(node):
        if node in visiting:
            return True
        if node in visited:
            return False
        visiting.add(node)
        for neighbor in graph.get(node, ()):
            if visit(neighbor):
                return True
        visiting.discard(node)
        visited.add(node)
        return False

    return any(visit(node) for node in graph)
