"""Observe runner source resolution without executing the project's tests."""

from __future__ import annotations

import ast
import contextlib
import fnmatch
import glob
import hashlib
import importlib.metadata
import importlib.util
import inspect
import json
import os
import re
import shlex
import site
import stat
import subprocess
import sys
import sysconfig
import tokenize
from io import BytesIO
from pathlib import Path

try:
    from . import autocode_python_tests as python_tests
except ImportError:
    import autocode_python_tests as python_tests

MAX_FILES = 1000
MAX_CAPTURE_BYTES = 2 * 1024 * 1024
# The observers read every source and test file the command loads, as its runner does. The probe's own time limit
# (autocode_source_binding runs it for 90 seconds) bounds what that costs. A cap on how many files or bytes a project
# may have turned its size into a failed proof: a Go service of 1,400 files and 19 MB never established one (#4560).
# MAX_FILES and MAX_CAPTURE_BYTES still bound the interpreter's startup files and single configuration files.
# The capture holds one row per observed file; this bound guards against a corrupt capture, not a large project.
MAX_RESULT_BYTES = 64 * 1024 * 1024
APPORT_STARTUP = (
    "# install the apport exception handler if available\n"
    "try:\n"
    "    import apport_python_hook\n"
    "except ImportError:\n"
    "    pass\n"
    "else:\n"
    "    apport_python_hook.install()\n"
)
DISTUTILS_PRECEDENCE_PTH = (
    "import os; var = 'SETUPTOOLS_USE_DISTUTILS'; enabled = os.environ.get(var, 'local') == 'local'; "
    "enabled and __import__('_distutils_hack').add_shim(); \n"
)
ZOPE_NSPKG_PTH = (
    "import sys, types, os;has_mfs = sys.version_info > (3, 5);"
    "p = os.path.join(sys._getframe(1).f_locals['sitedir'], *('zope',));"
    "importlib = has_mfs and __import__('importlib.util');"
    "has_mfs and __import__('importlib.machinery');"
    "m = has_mfs and sys.modules.setdefault('zope', importlib.util.module_from_spec("
    "importlib.machinery.PathFinder.find_spec('zope', [os.path.dirname(p)])));"
    "m = m or sys.modules.setdefault('zope', types.ModuleType('zope'));"
    "mp = (m or []) and m.__dict__.setdefault('__path__',[]);(p not in mp) and mp.append(p)"
)
NODE_FLAG_OPTIONS = {
    "--test",
    "--test-only",
    "--test-force-exit",
    "--no-warnings",
    "--no-deprecation",
    "--enable-source-maps",
    "--experimental-strip-types",
    "--no-strip-types",
    "--experimental-transform-types",
    "--experimental-test-coverage",
}
NODE_VALUE_OPTIONS = {
    "--require",
    "-r",
    "--import",
    "--conditions",
    "-C",
    "--loader",
    "--experimental-loader",
    "--test-concurrency",
    "--test-name-pattern",
    "--test-skip-pattern",
    "--test-timeout",
    "--test-isolation",
    "--experimental-test-isolation",
    "--test-shard",
    "--test-global-setup",
    "--test-coverage-branches",
    "--test-coverage-functions",
    "--test-coverage-lines",
    "--test-coverage-exclude",
    "--test-coverage-include",
    "--unhandled-rejections",
}
GO_VALUE_OPTIONS = {
    "-run",
    "-bench",
    "-fuzz",
    "-count",
    "-timeout",
    "-p",
    "-parallel",
    "-cpu",
    "-shuffle",
    "-mod",
    "-modfile",
    "-tags",
    "-covermode",
    "-coverpkg",
    "-exec",
    "-toolexec",
    "-overlay",
    "-pgo",
    "-gcflags",
    "-asmflags",
    "-ldflags",
}
PYTHON_VALUE_OPTIONS = {
    "-p",
    "-o",
    "-c",
    "-k",
    "-m",
    "--override-ini",
    "--rootdir",
    "--confcutdir",
    "--import-mode",
    "--tb",
    "--assert",
    "--maxfail",
    "--ignore",
    "--ignore-glob",
    "--deselect",
    "--color",
    "--capture",
    "--junitxml",
    "--xml",
    "--rootpath",
    "--start-directory",
    "--pattern",
    "-t",
    "--top-level-directory",
    "--durations",
}
IMPORT_PATTERN = re.compile(r"(?:\brequire\s*\(\s*|\bfrom\s+|\bimport\s*\(\s*|\bimport\s+)['\"]([^'\"]+)['\"]")


def _write(path, result):
    path = Path(path)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    data = json.dumps(result, sort_keys=True).encode()
    if len(data) > MAX_RESULT_BYTES:
        data = json.dumps({"observations": [], "errors": ["source-resolution capture is too large"]}).encode()
    temporary.write_bytes(data)
    os.replace(temporary, path)


def _run(command, cwd, *, input=None):
    try:
        completed = subprocess.run(command, cwd=cwd, input=input, capture_output=True, text=True, timeout=45)
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, "", str(error)
    return completed.returncode, completed.stdout, completed.stderr


def _tail(text):
    return text[-2000:]


def _selectors(words, value_options, *, stop=()):
    selected, index = [], 0
    while index < len(words):
        word = words[index]
        if word in stop:
            break
        if word in value_options:
            index += 2
            continue
        if word.startswith("-"):
            index += 1
            continue
        selected.append(word)
        index += 1
    return selected


GO_FLAG_PATTERN = re.compile(r"^-(?:buildvcs=(?:true|false)|p=\d+|trimpath(?:=(?:true|false))?)$")


def _go_flags_observed(flags) -> bool:
    try:
        words = shlex.split(flags)
    except ValueError:
        return False
    return bool(words) and all(GO_FLAG_PATTERN.fullmatch(word) for word in words)


def _go(request):
    words = shlex.split(request["command"])
    offset = 1 if words and words[0] in ("env", "/usr/bin/env", "/bin/env") else 0
    while offset < len(words) and re.match(r"^[A-Za-z_][A-Za-z_0-9]*=", words[offset]):
        offset += 1
    if len(words) < offset + 2 or Path(words[offset]).name not in ("go", "go.exe") or words[offset + 1] != "test":
        return [], ["the Go command is not a literal test invocation"]
    prefix, executable = words[:offset], words[offset]
    arguments = words[offset + 2 :]
    if any(
        word in ("-overlay", "-exec", "-toolexec") or word.startswith(("-overlay=", "-exec=", "-toolexec="))
        for word in arguments
    ):
        return [], ["Go wrapper or overlay source resolution is not observed"]
    root = Path(request["root"])
    selectors = _selectors(arguments, GO_VALUE_OPTIONS, stop=("-args", "--")) or ["."]
    observations, errors = [{"kind": "go_root", "path": str(root.resolve()), "role": "root"}], []
    code, stdout, stderr = _run(
        [*prefix, executable, "env", "GOMOD", "GOROOT", "GOMODCACHE", "GOWORK", "GOFLAGS"], root
    )
    values = stdout.splitlines() if code == 0 else []
    module = values[0].strip() if values else ""
    goroot = Path(values[1]).resolve() if len(values) > 1 and values[1] else None
    modcache = Path(values[2]).resolve() if len(values) > 2 and values[2] else None
    gowork = values[3].strip() if len(values) > 3 else ""
    configured_flags = values[4].strip() if len(values) > 4 else ""
    if code != 0:
        errors.append("go env source roots failed: " + _tail(stderr or stdout))
    else:
        if configured_flags and not _go_flags_observed(configured_flags):
            errors.append("configured GOFLAGS source resolution is not observed")
    build_flags = []
    index = 0
    while index < len(arguments):
        word = arguments[index]
        if word in ("-mod", "-modfile", "-tags", "-coverpkg"):
            if index + 1 >= len(arguments):
                errors.append(f"Go flag {word} has no value")
            else:
                build_flags.extend(arguments[index : index + 2])
                if word == "-modfile":
                    observations.append(
                        {"kind": "go_module", "path": str((root / arguments[index + 1]).resolve()), "role": "root"}
                    )
                index += 1
        elif word.startswith(("-mod=", "-modfile=", "-tags=", "-coverpkg=")):
            build_flags.append(word)
            if word.startswith("-modfile="):
                observations.append(
                    {"kind": "go_module", "path": str((root / word.split("=", 1)[1]).resolve()), "role": "root"}
                )
        index += 1
    code, stdout, stderr = _run(
        [*prefix, executable, "list", "-deps", "-f", "{{.Dir}}", *build_flags, *selectors], root
    )
    if code == 0:
        directories = [line.strip() for line in stdout.splitlines() if line.strip()]
    elif module == "/dev/null":
        directories = [str(root)]
    else:
        errors.append("go list could not establish package directories: " + _tail(stderr or stdout))
        directories = []
    # A run that listed no package loaded no source from any module: the module above an
    # empty first-Go base owns nothing this run executed, so it is not an outside-copy hold.
    if directories or code != 0:
        if module and module != "/dev/null":
            observations.append({"kind": "go_module", "path": module, "role": "root"})
        if gowork and gowork != "off":  # GOWORK=off is Go's switch for "no workspace", not a path
            observations.append({"kind": "go_module", "path": gowork, "role": "root"})
    sources = []
    for value in directories:
        path = Path(value).resolve()
        dependency = any(root and path.is_relative_to(root) for root in (goroot, modcache))
        kind = "go_dependency" if dependency else "go_package"
        observations.append({"kind": kind, "path": str(path), "role": "dependency" if dependency else "source"})
        if not dependency:
            sources.append(path)
    for directory in sources:
        for source in sorted(Path(directory).glob("*.go")):
            try:
                text = source.read_text()
                if request.get("workspace") and request["workspace"] in text:
                    errors.append(f"Go source names the live workspace directly: {source}")
                if re.search(r"\bplugin\.Open\s*\(", text):
                    errors.append(f"Go dynamic plugin source resolution is not observed: {source}")
            except (OSError, UnicodeError):
                errors.append(f"Go test source could not be observed: {source}")
    return observations, errors


def _node_files(root, files):
    suffixes = (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts")
    patterns = (
        "**/*.test.*",
        "**/*-test.*",
        "**/*_test.*",
        "**/test-*.*",
        "**/test.*",
        "test/**/*.*",
        "**/test/**/*.*",
    )
    candidates = []
    for value in files:
        path = root / value
        if "node_modules" in path.parts or "node_modules" in path.resolve().parts:
            raise ValueError("explicit Node test selectors under node_modules are not observed")
        candidates.extend(root.glob(value) if any(char in value for char in "*?[") else [path])
    if not files:
        for pattern in patterns:
            candidates.extend(root.rglob(pattern))
    found = []
    for path in candidates:
        sources = path.rglob("*") if path.is_dir() else [path]
        for source in sources:
            if files and "node_modules" in source.resolve().parts:
                raise ValueError("explicit Node test selectors under node_modules are not observed")
            if "node_modules" in source.parts or source.suffix not in suffixes or not source.is_file():
                continue
            found.append(str(source.resolve()))
    return list(dict.fromkeys(found))


def _node_arguments(arguments):
    selectors = []
    test = False
    index = 0
    while index < len(arguments):
        word = arguments[index]
        if word == "--":
            selectors.extend(arguments[index + 1 :])
            break
        if word.startswith("-r="):
            raise ValueError("Node short require equals syntax is not a test invocation")
        if word in NODE_VALUE_OPTIONS:
            if index + 1 >= len(arguments) or arguments[index + 1].startswith("-"):
                raise ValueError(f"Node option {word} has no observable value")
            index += 2
            continue
        if "=" in word and word.split("=", 1)[0] in NODE_VALUE_OPTIONS:
            index += 1
            continue
        if word in NODE_FLAG_OPTIONS:
            test |= word == "--test"
            index += 1
            continue
        if word.startswith("-"):
            raise ValueError(f"Node option is not observed: {word}")
        if not test:
            raise ValueError("the Node command executes a script rather than its test runner")
        selectors.append(word)
        index += 1
    if not test:
        raise ValueError("the Node command is not a literal test invocation")
    return selectors


def _node_preloads(root, arguments):
    values = []
    index = 0
    while index < len(arguments):
        word = arguments[index]
        if word == "--":
            break
        if word in ("--require", "-r"):
            index += 1
            if index >= len(arguments):
                raise ValueError("Node preload has no path")
            values.append(arguments[index])
        elif word.startswith("--require="):
            values.append(word.split("=", 1)[1])
        index += 1
    files = []
    for value in values:
        path = (root / value).resolve()
        if not path.is_relative_to(root.resolve()) or path.suffix != ".cjs":
            raise ValueError("Node preload source resolution is not observed")
        try:
            if path.is_symlink() or path.stat().st_size > MAX_CAPTURE_BYTES:
                raise ValueError("Node preload is not a bounded regular file")
            text = path.read_text()
        except OSError as error:
            raise ValueError(f"Node preload could not be observed: {error}") from error
        remaining = text.lstrip()
        decoder = json.JSONDecoder()
        while remaining:
            match = re.match(r"(?:globalThis|global)\.([A-Za-z_$][\w$]*)\s*=\s*", remaining)
            if not match or match.group(1) in {
                "process",
                "global",
                "globalThis",
                "require",
                "module",
                "exports",
                "__proto__",
                "constructor",
                "prototype",
            }:
                raise ValueError("Node preload is not a deterministic global assignment")
            _value, end = decoder.raw_decode(remaining, match.end())
            remaining = remaining[end:].lstrip()
            if not remaining:
                break
            if not remaining.startswith(";"):
                raise ValueError("Node preload is not a deterministic global assignment")
            remaining = remaining[1:].lstrip()
            if not remaining:
                break
            if remaining.startswith(";"):
                raise ValueError("Node preload contains an empty statement")
        if not text.strip():
            raise ValueError("Node preload is empty")
        files.append(str(path))
    return files


def _node(request):
    words = shlex.split(request["command"])
    offset = 1 if words and words[0] in ("env", "/usr/bin/env", "/bin/env") else 0
    while offset < len(words) and re.match(r"^[A-Za-z_][A-Za-z_0-9]*=", words[offset]):
        offset += 1
    if (
        len(words) < offset + 2
        or Path(words[offset]).name not in ("node", "node.exe")
        or "--test" not in words[offset + 1 :]
    ):
        return [], ["the Node command is not a literal test invocation"]
    prefix, executable = words[:offset], words[offset]
    arguments = words[offset + 1 :]
    if os.environ.get("NODE_OPTIONS") or any(
        word == "NODE_OPTIONS" or word.startswith("NODE_OPTIONS=") for word in prefix
    ):
        return [], ["NODE_OPTIONS source resolution is not observed"]
    if any(word == "--conditions" or word.startswith("--conditions=") or word == "-C" for word in arguments):
        return [], ["Node conditional source resolution is not observed"]
    if any(
        word in ("--import", "--loader", "--experimental-loader", "--test-global-setup")
        or word.startswith(("--import=", "--loader=", "--experimental-loader=", "--test-global-setup="))
        or word == "--test-reporter"
        or word.startswith("--test-reporter=")
        for word in arguments
    ):
        return [], ["Node preload, loader or global-setup source resolution is not observed"]
    root = Path(request["root"])
    try:
        selectors = _node_arguments(arguments)
        preloads = _node_preloads(root, arguments)
    except ValueError as error:
        return [], [str(error)]
    package_path = root / "package.json"
    package = {}
    if package_path.is_symlink():
        return [], ["package.json is a link"]
    if package_path.is_file():
        try:
            if package_path.stat().st_size > MAX_CAPTURE_BYTES:
                raise ValueError("package.json exceeds the observation bound")
            data = package_path.read_bytes()
            if request.get("package_sha256") and hashlib.sha256(data).hexdigest() != request["package_sha256"]:
                return [], ["package.json changed after the test command was classified"]
            package = json.loads(data)
            if not isinstance(package, dict):
                return [], ["package.json is not an object"]
        except (OSError, ValueError) as error:
            return [], [f"package.json could not be read: {error}"]
    if request.get("npm_test") and not package_path.is_file():
        return [], ["the observed npm package disappeared before source resolution"]
    script = r"""
import fs from 'node:fs';
import path from 'node:path';
import {execFileSync} from 'node:child_process';
import {createRequire} from 'node:module';
import {fileURLToPath, pathToFileURL} from 'node:url';
const request = JSON.parse(fs.readFileSync(0, 'utf8'));
const root = path.resolve(request.root);
let rootPrefix = root + path.sep;
try { rootPrefix = fs.realpathSync(root) + path.sep; } catch (error) { /* keep the unresolved prefix */ }
const observations = [{kind: 'node_root', path: root, role: 'root'}];
const errors = [];
const pattern = /(\brequire\s*\(\s*|\bfrom\s+|\bimport\s*\(\s*|\bimport\s+)['"]([^'"]+)['"]/g;
if (request.package_root) observations.push({kind: 'node_package', path: root, role: 'root'});
if (request.name && request.exports) {
  try {
    const resolved = createRequire(path.join(root, 'package.json')).resolve(request.name);
    observations.push({kind: 'node_self', path: resolved, role: 'source'});
  } catch (error) { observations.push({kind: 'node_self', name: request.name, path: null, role: 'source'}); }
}
const queue = [...request.files, ...request.preloads];
const seen = new Set();
const resolvedBare = new Map();
const recordImport = (specifier, resolved) => {
  const dependency = resolved.includes(`${path.sep}node_modules${path.sep}`);
  observations.push({kind: 'node_import', name: specifier, path: resolved,
    role: dependency ? 'dependency' : 'source'});
  if (!dependency && resolved.startsWith(rootPrefix) && !seen.has(resolved)) queue.push(resolved);
};
for (let index = 0; index < queue.length; index++) {
  const file = queue[index];
  if (seen.has(file)) continue;
  seen.add(file);
  let text;
  try {
    text = fs.readFileSync(file, 'utf8');
  }
  catch (error) { errors.push(`test file could not be read: ${file}: ${error.message}`); continue; }
  const isTest = request.files.includes(file);
  observations.push({kind: isTest ? 'node_test' : 'node_source', path: file, role: isTest ? 'test' : 'source'});
  if (request.workspace && text.includes(request.workspace)) {
    errors.push(`${isTest ? 'test' : 'source'} file names the live workspace directly: ${file}`);
  }
  const literals = [...text.matchAll(pattern)];
  const withoutLiterals = text.replace(pattern, '');
  if (/\brequire\b/.test(withoutLiterals) || /\bimport\s*(?:\?\.)?\s*\(/.test(withoutLiterals) || /\bimport\s*\.\s*meta\s*\.\s*resolve\b/.test(text) || /\b(?:eval|Function|vm|SourceTextModule|SyntheticModule|register|registerHooks|createRequire|_load|_resolveFilename|_extensions|dlopen|runInThisContext|runInNewContext|compileFunction)\b/.test(text) || /\bmodule\s*\.\s*paths\b/.test(text) || /(?:\.\s*NODE_PATH\b|\[\s*['"]NODE_PATH['"]\s*\])/.test(text)) {
    errors.push(`Node dynamic source resolution is not observed: ${file}`);
  }
  const pending = [];
  for (const match of literals) {
    const specifier = match[2];
    if (specifier.startsWith('node:')) continue;
    const relative = specifier.startsWith('./') || specifier.startsWith('../') || specifier.startsWith('/');
    if (!match[1].startsWith('require') && !relative) { pending.push(specifier); continue; }
    try {
      // import.meta.resolve ignores its parent URL in an -e module, so a relative import
      // joined the process directory instead of the importing file; resolve every literal
      // from the file that names it.
      const resolved = match[1].startsWith('require')
        ? createRequire(file).resolve(specifier)
        : fileURLToPath(new URL(specifier, pathToFileURL(file)));
      if (resolved === specifier || String(resolved).startsWith('node:')) continue;
      recordImport(specifier, resolved);
    } catch (error) {
      if (error.code === 'MODULE_NOT_FOUND' || error.code === 'ERR_MODULE_NOT_FOUND') {
        observations.push({kind: 'node_import', name: specifier, path: null, role: 'source'});
      } else { errors.push(`import resolution failed: ${file}: ${specifier}: ${error.message}`); }
    }
  }
  // A bare import follows the package's export conditions, which only import.meta.resolve
  // applies; in this -e module it resolves from the process directory, so this file's
  // directory resolves in a child standing there, cached per directory and specifier.
  if (pending.length) {
    const dir = path.dirname(file);
    let known = resolvedBare.get(dir);
    if (!known) { known = new Map(); resolvedBare.set(dir, known); }
    const missing = [...new Set(pending)].filter((specifier) => !known.has(specifier));
    if (missing.length) {
      if (known.size + missing.length > 256) {
        errors.push('Node import resolution exceeded its directory bound');
        break;
      }
      try {
        const rows = JSON.parse(execFileSync(process.execPath,
          ['--input-type=module', '-e',
           'const s=JSON.parse(process.argv[1]);const o=[];for(const x of s){try{o.push([x,import.meta.resolve(x)])}catch(error){o.push([x,null])}}process.stdout.write(JSON.stringify(o))',
           JSON.stringify(missing)],
          {cwd: dir, encoding: 'utf8', timeout: 30000, maxBuffer: 1048576}));
        for (const [specifier, url] of rows) known.set(specifier, url);
      } catch (error) { errors.push(`bare import resolution failed in ${dir}: ${error.message}`); }
    }
    for (const specifier of new Set(pending)) {
      const url = known.get(specifier);
      if (url === undefined) continue;
      if (!url) { observations.push({kind: 'node_import', name: specifier, path: null, role: 'source'}); continue; }
      if (url.startsWith('node:')) continue;
      try { recordImport(specifier, fileURLToPath(url)); }
      catch (error) { errors.push(`import resolution failed: ${specifier}: ${url}`); }
    }
  }
}
process.stdout.write(JSON.stringify({observations, errors}));
"""
    payload = json.dumps(
        {
            "root": str(root),
            "workspace": request.get("workspace"),
            "package_root": package_path.is_file(),
            "name": package.get("name"),
            "exports": package.get("exports"),
            "files": _node_files(root, selectors),
            "preloads": preloads,
            "npm_test": request.get("npm_test") is True,
        }
    )
    code, stdout, stderr = _run([*prefix, executable, "--input-type=module", "-e", script], root, input=payload)
    if code != 0:
        return [], ["Node source-resolution probe failed: " + _tail(stderr or stdout)]
    try:
        result = json.loads(stdout)
    except ValueError:
        return [], ["Node source-resolution probe returned invalid JSON"]
    return result.get("observations") or [], result.get("errors") or []


def _module_name(path, root):
    relative = path.relative_to(root)
    parts = list(relative.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _python_targets(words, kind, root, *, script=False, file_patterns=None, skip_roots=(), tree=None):
    root = Path(root).resolve()
    tree_root = Path(tree).resolve() if tree is not None else root
    value_options = (PYTHON_VALUE_OPTIONS - {"-c"}) | {"-s"} if kind == "unittest" else PYTHON_VALUE_OPTIONS
    values = [] if script else _selectors(words, value_options, stop=("--",))
    discover = False
    discover_start_arg = None
    discover_pattern = "test*.py"
    if kind == "unittest" and values[:1] == ["discover"]:
        discover = True
        discover_args = values[1:]
        values = []
        index = 0
        while index < len(words):
            word = words[index]
            if word == "--":
                break
            if word in ("-s", "--start-directory") and index + 1 < len(words):
                discover_start_arg = words[index + 1]
                index += 2
                continue
            if word.startswith(("-s=", "--start-directory=")):
                discover_start_arg = word.split("=", 1)[1]
                index += 1
                continue
            if word.startswith("-s") and not word.startswith("--") and len(word) > 2:
                discover_start_arg = word[2:]
                index += 1
                continue
            if word in ("-p", "--pattern") and index + 1 < len(words):
                discover_pattern = words[index + 1]
                index += 2
                continue
            if word.startswith(("-p=", "--pattern=")):
                discover_pattern = word.split("=", 1)[1]
                index += 1
                continue
            if word.startswith("-p") and not word.startswith("--") and len(word) > 2:
                discover_pattern = word[2:]
                index += 1
                continue
            if word in value_options:
                index += 2
                continue
            index += 1
        if discover_start_arg is None and discover_args:
            discover_start_arg = discover_args[0]
        if discover_pattern == "test*.py" and len(discover_args) > 1:
            discover_pattern = discover_args[1]

    ignored = []
    if kind == "pytest":
        if len(values) > 1 and not {"--keep-duplicates", "--keepduplicates", "--pyargs"}.intersection(words):
            from _pytest import main as runner

            paths = [root / value.partition("::")[0] for value in values]
            if all(path.exists() for path in paths):
                if hasattr(runner, "normalize_collection_arguments"):
                    args_in = [runner.resolve_collection_argument(root, value, i) for i, value in enumerate(values)]
                    values = [values[item.original_index] for item in runner.normalize_collection_arguments(args_in)]
                else:
                    # Older pytest caches the ancestors on the way to each explicit child
                    # and skips those already collected directories during discovery.
                    ancestors = {parent for path in paths for parent in path.parents}
                    values = [value for value, path in zip(values, paths, strict=True) if path not in ancestors]
        args = iter(words)
        for word in args:
            if word == "--":
                break
            option, equal, value = word.partition("=")
            if option in ("--ignore", "--ignore-glob"):
                if not equal:
                    value = next(args, "")
                pattern = os.path.abspath(root / value)
                ignored.append(glob.escape(pattern) if option == "--ignore" else pattern)
            elif word in value_options:
                next(args, None)

    env_roots = tuple(Path(item).resolve() for item in skip_roots)
    prefix_path = Path(sys.prefix).resolve()
    active_venv = prefix_path if prefix_path != Path(sys.base_prefix).resolve() else None
    targets = []
    selected_dirs = []
    dir_conftests = []

    def matches_test_file(path):
        if discover:
            return fnmatch.fnmatch(path.name, discover_pattern)
        if file_patterns is not None:
            from _pytest.python import path_matches_patterns

            return path_matches_patterns(path, file_patterns)
        return bool(python_tests.TEST_MODULE.match(path.name))

    def importable_name(path):
        # A file inside an __init__ chain imports by its dotted path from the root; below one,
        # the runner imports it as a top-level module from its own directory (pytest, unittest).
        if not path.is_relative_to(root):
            return path.stem
        relative = path.relative_to(root)
        parents = [root]
        for part in relative.parts[:-1]:
            parents.append(parents[-1] / part)
        if all((parent / "__init__.py").is_file() for parent in parents[1:]):
            return _module_name(path, root)
        return path.stem

    def collect_directory(directory, *, require_init=False):
        # Pytest matches children during traversal, never the explicit starting path.
        found = []
        visited = set()
        for current, dirs, filenames in os.walk(directory, followlinks=True):
            current_path = Path(current)
            resolved_dir = current_path.resolve()
            try:
                st = resolved_dir.stat()
            except OSError:
                dirs[:] = []
                continue
            key = (st.st_dev, st.st_ino)
            if key in visited:
                dirs[:] = []
                continue
            visited.add(key)
            kept = []
            for name in sorted(dirs):
                if name in {".git", "__pycache__", "node_modules", ".autocode"}:
                    continue
                if name in {".venv", "venv"} and (current_path / name / "pyvenv.cfg").is_file():
                    continue
                if require_init and not (current_path / name / "__init__.py").is_file():
                    continue
                if any(fnmatch.fnmatch(str(current_path / name), pattern) for pattern in ignored):
                    continue
                child = (current_path / name).resolve()
                if (active_venv is not None and (child == active_venv or child.is_relative_to(active_venv))) or any(
                    child == env or child.is_relative_to(env) for env in env_roots
                ):
                    continue
                if not child.is_relative_to(tree_root):
                    selected_dirs.append(child)
                    continue
                kept.append(name)
            dirs[:] = kept
            for name in sorted(filenames):
                if not name.endswith(".py"):
                    continue
                member = (current_path / name).resolve()
                if kind == "pytest" and name == "conftest.py":
                    dir_conftests.append(member)
                    continue
                if any(fnmatch.fnmatch(str(current_path / name), pattern) for pattern in ignored):
                    continue
                if matches_test_file(current_path / name):
                    found.append((importable_name(member), member))
        return found

    if discover:
        if discover_start_arg is None:
            selected_dirs.append(root)
            return collect_directory(root, require_init=True), selected_dirs, dir_conftests
        fs_start = (root / discover_start_arg).resolve()
        if fs_start.is_dir():
            selected_dirs.append(fs_start)
            return collect_directory(fs_start, require_init=True), selected_dirs, dir_conftests
        if re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", discover_start_arg):
            pkg_dir = root.joinpath(*discover_start_arg.split(".")).resolve()
            targets.append((discover_start_arg, None))
            if pkg_dir.is_dir():
                selected_dirs.append(pkg_dir)
                targets.extend(collect_directory(pkg_dir, require_init=(pkg_dir / "__init__.py").is_file()))
            else:
                saved_modules = sys.modules.copy()
                try:
                    spec = importlib.util.find_spec(discover_start_arg)
                except (Exception, SystemExit):
                    spec = None
                finally:
                    sys.modules.clear()
                    sys.modules.update(saved_modules)
                is_regular = spec is not None and spec.origin not in (None, "namespace")
                for location in getattr(spec, "submodule_search_locations", None) or ():
                    loc_path = Path(location).resolve()
                    selected_dirs.append(loc_path)
                    if loc_path.is_dir():
                        targets.extend(collect_directory(loc_path, require_init=is_regular))
            return list(dict.fromkeys(targets)), list(dict.fromkeys(selected_dirs)), list(dict.fromkeys(dir_conftests))
        selected_dirs.append(fs_start)
        return [], selected_dirs, dir_conftests

    matched_directory = False
    for value in values:
        selector = value.partition("::")[0] if kind == "pytest" and "::" in value else value
        if not selector:
            continue
        path = (root / selector).resolve()
        if path.suffix == ".py" and path.is_file():
            targets.append((importable_name(path), path))
        elif kind == "pytest" and path.is_dir():
            matched_directory = True
            selected_dirs.append(path)
            targets.extend(collect_directory(path))
        elif any(char in selector for char in "*?["):
            pattern = selector if os.path.isabs(selector) else str(root / selector)
            prefix_text = re.split(r"[*?\[]", selector, maxsplit=1)[0]
            if prefix_text:
                prefix_path = Path(prefix_text)
                if not prefix_path.is_absolute():
                    prefix_path = root / prefix_path
                selected_dirs.append(prefix_path.resolve())
            for entry in sorted(glob.glob(pattern, recursive=True)):
                resolved = Path(entry).resolve()
                if resolved.suffix == ".py" and resolved.is_file():
                    targets.append((importable_name(resolved), resolved))
                elif kind == "pytest" and resolved.is_dir():
                    matched_directory = True
                    selected_dirs.append(resolved)
                    targets.extend(collect_directory(resolved))
                elif kind == "unittest" and resolved.is_dir():
                    if not resolved.is_relative_to(tree_root):
                        selected_dirs.append(resolved)
                    elif resolved != root and resolved.is_relative_to(root):
                        mod = ".".join(resolved.relative_to(root).parts)
                        if re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", mod):
                            targets.append((mod, None))
        elif re.match(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*$", selector):
            targets.append((selector, None))
    if targets or matched_directory:
        return list(dict.fromkeys(targets)), list(dict.fromkeys(selected_dirs)), list(dict.fromkeys(dir_conftests))
    selected_dirs.append(root)
    return (
        collect_directory(root, require_init=(kind == "unittest")),
        list(dict.fromkeys(selected_dirs)),
        list(dict.fromkeys(dir_conftests)),
    )


def _python_file_root(node, filename):
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("str", "Path"):
        if len(node.args) != 1 or node.keywords:
            raise ValueError(f"unsupported {node.func.id}() in an import path")
        return _python_file_root(node.args[0], filename)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("abspath", "dirname")
        and len(node.args) == 1
        and not node.keywords
        and isinstance(node.func.value, ast.Attribute)
        and node.func.value.attr == "path"
        and isinstance(node.func.value.value, ast.Name)
        and node.func.value.value.id == "os"
    ):
        value = _python_file_root(node.args[0], filename)
        return value.resolve() if node.func.attr == "abspath" else value.parent
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "Path"
        and len(node.args) == 1
        and not node.keywords
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "pathlib"
        and isinstance(node.args[0], ast.Name)
        and node.args[0].id == "__file__"
    ):
        return Path(filename)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "resolve"
        and not node.args
        and not node.keywords
    ):
        return _python_file_root(node.func.value, filename)
    if isinstance(node, ast.Name) and node.id == "__file__":
        return Path(filename)
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "parents"
        and isinstance(node.slice, ast.Constant)
        and isinstance(node.slice.value, int)
        and node.slice.value >= 0
    ):
        return _python_file_root(node.value.value, filename).parents[node.slice.value]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        right = _python_file_root(node.right, filename)
        if right.is_absolute():
            raise ValueError("absolute path division is not an observed import root")
        return _python_file_root(node.left, filename) / right
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return Path(node.value)
    raise ValueError("unsupported expression in an import path")


def _python_path_mutation(statement, filename):
    if not isinstance(statement, ast.Expr) or not isinstance(statement.value, ast.Call):
        return None
    node = statement.value
    owner = node.func.value if isinstance(node.func, ast.Attribute) else None
    if not (
        isinstance(node.func, ast.Attribute)
        and node.func.attr in ("insert", "append")
        and isinstance(owner, ast.Attribute)
        and owner.attr == "path"
        and isinstance(owner.value, ast.Name)
        and owner.value.id == "sys"
    ):
        return None
    if node.func.attr == "insert" and (
        len(node.args) != 2
        or not isinstance(node.args[0], ast.Constant)
        or not isinstance(node.args[0].value, int)
        or node.args[0].value < 0
    ):
        raise ValueError("unsupported sys.path mutation")
    if node.func.attr == "append" and len(node.args) != 1:
        raise ValueError("unsupported sys.path append")
    if node.keywords:
        raise ValueError("unsupported sys.path keyword")
    return (
        node.func.attr,
        node.args[0].value if node.func.attr == "insert" else 0,
        _python_file_root(node.args[-1], filename).resolve(),
    )


def _stdlib_only(statement):
    """Whether one top-level statement imports nothing from the project's own namespace."""
    if isinstance(statement, ast.Import):
        return all(alias.name.partition(".")[0] in sys.stdlib_module_names for alias in statement.names)
    if isinstance(statement, ast.ImportFrom):
        if statement.level:
            return False
        return bool(statement.module) and statement.module.partition(".")[0] in sys.stdlib_module_names
    return False


def _python_import_paths(parsed, filename):
    mutations = []
    recognized = set()
    prelude = True
    for statement in parsed.body:
        mutation = _python_path_mutation(statement, filename)
        if mutation is not None:
            # A literal __file__-rooted insert is deterministic after stdlib imports; after the
            # project's own imports it is held, because those ran against a different resolution
            # than the ones below it (their loading order is then part of the proof's question).
            if not prelude:
                raise ValueError("sys.path mutation after project execution is not observed")
            mutations.append(mutation)
            recognized.add(id(statement.value.func.value))
            continue
        if (
            prelude
            and isinstance(statement, ast.Expr)
            and isinstance(statement.value, ast.Constant)
            and isinstance(statement.value.value, str)
        ):
            continue
        if prelude and _stdlib_only(statement):
            continue
        prelude = False
    nodes = list(ast.walk(parsed))
    sys_aliases = {"sys"}
    for node in nodes:
        if isinstance(node, ast.Import):
            sys_aliases.update(alias.asname or alias.name for alias in node.names if alias.name == "sys")
            if any(alias.name.partition(".")[0] in {"builtins", "importlib"} for alias in node.names):
                raise ValueError("Python dynamic source resolution or import machinery mutation is not observed")
        elif isinstance(node, ast.ImportFrom):
            if node.module and node.module.partition(".")[0] in {"builtins", "importlib"}:
                raise ValueError("Python dynamic source resolution or import machinery mutation is not observed")
            if node.module == "sys" and any(alias.name in {"path", "modules"} for alias in node.names):
                raise ValueError("Python dynamic source resolution or import machinery mutation is not observed")
    assigns = []
    for node in nodes:
        if isinstance(node, ast.Assign):
            assigns.append(node)
            if isinstance(node.value, ast.Name) and node.value.id in sys_aliases:
                sys_aliases.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.value, ast.Name)
            and node.value.id in sys_aliases
            and isinstance(node.target, ast.Name)
        ):
            sys_aliases.add(node.target.id)
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Delete)):
            targets = (
                node.targets
                if isinstance(node, ast.Assign)
                else [node.target]
                if hasattr(node, "target")
                else node.targets
            )
            if any(isinstance(target, ast.Name) and target.id in {"sys", "os", "pathlib"} for target in targets):
                raise ValueError("import bootstrap name is shadowed")

    def rooted_name(node):
        while isinstance(node, ast.Attribute):
            node = node.value
        return node.id if isinstance(node, ast.Name) else None

    computed_aliases = {"getattr", "setattr", "delattr", "vars"}
    changed = True
    while changed:
        changed = False
        for node in assigns:
            if isinstance(node.value, ast.Name) and node.value.id in computed_aliases:
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id not in computed_aliases:
                        computed_aliases.add(target.id)
                        changed = True

    dynamic = {
        "__import__",
        "import_module",
        "run_module",
        "run_path",
        "resolve_name",
        "find_spec",
        "module_from_spec",
        "spec_from_file_location",
        "addsitedir",
    }
    for node in nodes:
        if isinstance(node, ast.Name) and node.id in {"__import__", "__builtins__"}:
            raise ValueError("Python dynamic source resolution or import machinery mutation is not observed")
        if isinstance(node, ast.Attribute):
            if node.attr in dynamic or node.attr in {"meta_path", "path_hooks", "modules", "__dict__"}:
                raise ValueError("Python dynamic source resolution or import machinery mutation is not observed")
            if node.attr == "path" and rooted_name(node.value) in sys_aliases and id(node) not in recognized:
                raise ValueError("unsupported sys.path access")
        if isinstance(node, ast.Call):
            if (
                isinstance(node.func, ast.Name)
                and node.func.id in computed_aliases
                and any(rooted_name(argument) in sys_aliases for argument in node.args)
            ):
                raise ValueError("computed sys.path mutation is not observed")
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr
                in {
                    "insert",
                    "append",
                    "extend",
                    "remove",
                    "pop",
                    "clear",
                }
                and rooted_name(node.func.value) in sys_aliases
                and id(node.func.value) not in recognized
            ):
                raise ValueError("unsupported aliased sys.path mutation")
        if (
            isinstance(node, ast.Subscript)
            and isinstance(node.ctx, (ast.Store, ast.Del))
            and rooted_name(node.value) in sys_aliases
        ):
            raise ValueError("Python dynamic source resolution or import machinery mutation is not observed")
    if mutations:
        protected = {"sys", "Path", "str", "__file__"}
        for node in nodes:
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)) and node.id in protected:
                raise ValueError(f"import bootstrap name is reassigned: {node.id}")
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Name) and node.value.id in sys_aliases:
                raise ValueError("the sys module is aliased during import bootstrap")
            if isinstance(node, ast.arg) and node.arg in protected:
                raise ValueError(f"import bootstrap name is shadowed: {node.arg}")
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name in protected:
                raise ValueError(f"import bootstrap name is shadowed: {node.name}")
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if (alias.asname or alias.name) in protected and alias.name != "Path":
                        raise ValueError(f"import bootstrap name is shadowed: {alias.asname or alias.name}")
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if (alias.asname or alias.name) in protected and alias.name != "sys":
                        raise ValueError(f"import bootstrap name is shadowed: {alias.asname or alias.name}")
    return mutations


def _site_paths():
    """The site directories as the interpreter names them, before links are followed.

    A proof copy's virtualenv is a view whose installed packages link to the person's own
    (autocode_dependency_dirs.expose, #4152 phase 2): a package resolves outside the view's
    ``site-packages`` but was found inside it, so it is classified by where it was found."""
    values = set()
    for key in ("purelib", "platlib"):
        value = sysconfig.get_paths().get(key)
        if value:
            values.add(Path(os.path.normpath(os.path.abspath(value))))
    with contextlib.suppress(AttributeError):
        values.update(Path(os.path.normpath(os.path.abspath(value))) for value in site.getsitepackages())
    return values


def _dependency_roots():
    values = set()
    for key in ("purelib", "platlib", "stdlib"):
        value = sysconfig.get_paths().get(key)
        if value:
            values.add(Path(value).resolve())
    with contextlib.suppress(AttributeError):
        values.update(Path(value).resolve() for value in site.getsitepackages())
    return values


def _origins(spec):
    if spec is None:
        return []
    if spec.origin not in (None, "built-in", "frozen"):
        return [spec.origin]
    return list(spec.submodule_search_locations or [])


def _pytest_plugins(arguments):
    found = []
    index = 0
    while index < len(arguments):
        word = arguments[index]
        value = None
        if word == "-p" and index + 1 < len(arguments):
            index += 1
            value = arguments[index]
        elif word.startswith("-p") and not word.startswith("--"):
            value = word[2:]
        if value and not value.startswith("no:"):
            found.append(value)
        index += 1
    return found


def _pytest_setup(arguments, root):
    try:
        from _pytest.config.findpaths import determine_setup
    except ImportError as error:
        return None, None, [f"pytest rootdir could not be observed: {error}"]
    inifile, overrides, rootdir = None, [], None
    index = 0
    while index < len(arguments):
        word = arguments[index]
        if word in ("-c", "--inifile"):
            index += 1
            if index < len(arguments):
                inifile = arguments[index]
        elif word.startswith(("--inifile=", "-c=")):
            inifile = word.split("=", 1)[1]
        elif word in ("-o", "--override-ini"):
            index += 1
            if index < len(arguments):
                overrides.append(arguments[index])
        elif word.startswith(("--override-ini=", "-o=")):
            overrides.append(word.split("=", 1)[1])
        elif word in ("--rootdir", "--rootpath"):
            index += 1
            if index < len(arguments):
                rootdir = arguments[index]
        elif word.startswith(("--rootdir=", "--rootpath=")):
            rootdir = word.split("=", 1)[1]
        index += 1
    try:
        # Older supported pytest releases apply -o after reading the file.
        accepts_overrides = "override_ini" in inspect.signature(determine_setup).parameters
        found, _inifile, inicfg, *_ = determine_setup(
            inifile=inifile,
            **({"override_ini": overrides} if accepts_overrides else {}),
            args=_selectors(arguments, PYTHON_VALUE_OPTIONS, stop=("--",)),
            rootdir_cmd_arg=rootdir,
            invocation_dir=root,
        )

        if not accepts_overrides:
            inicfg.update(item.split("=", 1) for item in overrides)

        def configured(name):
            value = inicfg.get(name) if inicfg is not None else None
            return getattr(value, "value", value)

        return found, configured, []
    except (Exception, SystemExit) as error:
        return None, None, [f"pytest rootdir probe failed: {error}"]


def _distro_pth_observed(path, text, dependencies) -> bool:
    """Whether an exact Ubuntu-managed startup hook only installs its own system package."""
    try:
        if path.is_symlink() or not any(path.resolve().is_relative_to(root) for root in dependencies):
            return False
        if text == DISTUTILS_PRECEDENCE_PTH:
            hack = sys.modules.get("_distutils_hack")
            origin = Path(str(getattr(hack, "__file__", "") or "")).resolve() if hack else None
            return hack is None or origin is not None and origin.is_relative_to(path.parent.resolve())
        if text.rstrip("\r\n") == ZOPE_NSPKG_PTH:
            namespace = sys.modules.get("zope")
            paths = getattr(namespace, "__path__", ()) if namespace is not None else ()
            entries = [Path(str(value)).resolve() for value in paths]
            return bool(entries) and all(
                any(entry == root or entry.is_relative_to(root) for root in dependencies) for entry in entries
            )
    except (OSError, TypeError, ValueError):
        return False
    return False


def _python_environment(prefix):
    environment = dict(os.environ)
    words = prefix[1:] if prefix[:1] in (("env",), ("/usr/bin/env",), ("/bin/env",)) else prefix
    for word in words:
        name, value = word.split("=", 1)
        environment[name] = value
    return environment


def _python_startup_errors(dependencies, editable_root=None, workspace=None, observations=None):
    errors = []
    if observations is None:
        observations = []
    editable_root = Path(editable_root).resolve() if editable_root else Path(python_tests.__file__).parent.resolve()
    base = Path(sys.base_prefix).resolve()
    try:
        interpreter_paths = [
            Path(sysconfig.get_path(name, vars={"base": str(base)})).resolve()
            for name in ("stdlib", "platstdlib", "purelib")
        ]
    except (OSError, ValueError, TypeError):
        interpreter_paths = []
    for name in ("sitecustomize", "usercustomize"):
        module = sys.modules.get(name)
        origin = Path(str(getattr(module, "__file__", "") or "")).resolve() if module is not None else None
        if module is None or not origin or not origin.is_file():
            continue
        # A startup hook the interpreter itself ships (Homebrew's path rewriting, Debian's
        # apport) is runtime custody: this probe runs under the same interpreter, so every
        # import path the hook added is the one this resolution already classifies. A hook
        # from anywhere else — a user site, PYTHONPATH or the project — still holds.
        if any(origin.is_relative_to(path) for path in interpreter_paths):
            continue
        try:
            text = origin.read_text()
            system = Path(sys.base_prefix).resolve()
            apport = sys.modules.get("apport_python_hook")
            apport_origin = Path(str(getattr(apport, "__file__", "") or "")).resolve() if apport else None
            bounded = (
                not origin.is_symlink()
                and origin.stat().st_size <= MAX_CAPTURE_BYTES
                and (
                    (
                        not text.strip()
                        and (any(origin.is_relative_to(root) for root in dependencies) or origin.is_relative_to(system))
                    )
                    or (
                        text == APPORT_STARTUP
                        and (apport is None or apport_origin is not None and apport_origin.is_relative_to(system))
                    )
                )
            )
        except (OSError, UnicodeError):
            bounded = False
        # Ubuntu ships an empty or apport-only stdlib startup hook; executable path changes stay unobserved.
        if not bounded:
            errors.append(f"Python {name} source resolution is not observed")
    scanned = 0
    for directory in dependencies:
        for path in sorted(directory.glob("*.pth")):
            scanned += 1
            if scanned > MAX_FILES:
                return [*errors, "Python startup path observation exceeded its file bound"]
            try:
                if path.is_symlink() or path.stat().st_size > MAX_CAPTURE_BYTES:
                    raise ValueError("not a bounded regular file")
                text = path.read_text()
                if _distro_pth_observed(path, text, dependencies):
                    continue
                for line in text.splitlines():
                    statement = line.strip()
                    if not statement.startswith(("import ", "import\t")):
                        continue
                    match = re.fullmatch(r"import (__editable___[A-Za-z0-9_]+_finder); \1\.install\(\)", statement)
                    finder = sys.modules.get(match.group(1)) if match else None
                    mapping = getattr(finder, "MAPPING", None)
                    virtualenv = sys.modules.get("_virtualenv") if statement == "import _virtualenv" else None
                    if (
                        mapping == {"autocode_cli": str(editable_root)}
                        and Path(str(getattr(finder, "__file__", "") or "")).resolve().is_relative_to(path.parent)
                    ) or (
                        virtualenv is not None
                        and Path(str(getattr(virtualenv, "__file__", "") or "")).resolve().is_relative_to(path.parent)
                    ):
                        continue
                    if workspace and workspace in text:
                        errors.append(f"Python executable startup path names the live workspace: {path}")
                    else:
                        # Startup tooling the interpreter environment itself installed (a coverage
                        # hook, a distro shim) is runtime custody: this probe runs under the same
                        # interpreter, and any path it adds is one this resolution already classifies.
                        observations.append(
                            {"kind": "python_module", "name": path.stem, "path": str(path), "role": "dependency"}
                        )
                    break
            except (OSError, UnicodeError, ValueError) as error:
                errors.append(f"Python startup path could not be observed: {path}: {error}")
    return errors, observations


def _python_test_files(start, excluded=(), *, namespace=False):
    files = []
    for path in sorted(start.rglob("test*.py")):
        if not python_tests.TEST_MODULE.match(path.name) or any(path.is_relative_to(root) for root in excluded):
            continue
        relative = path.relative_to(start)
        parents = [start]
        for part in relative.parts[:-1]:
            parents.append(parents[-1] / part)
        if namespace or all((parent / "__init__.py").is_file() for parent in parents[1:]):
            files.append(path.resolve())
    return files


def _component_parent_errors(path):
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("not a regular file")
            data = stream.read(MAX_CAPTURE_BYTES + 1)
        if len(data) > MAX_CAPTURE_BYTES:
            raise ValueError("source exceeds the observation bound")
        parsed = ast.parse(data.decode(), filename=str(path))
    except (OSError, UnicodeError, SyntaxError, ValueError) as error:
        raise ValueError(f"component family parent could not be observed: {error}") from error
    none_targets = {
        id(target)
        for node in ast.walk(parsed)
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "load_tests"
        and isinstance(node.value, ast.Constant)
        and node.value.value is None
        for target in node.targets
    }
    for node in ast.walk(parsed):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "__getattr__":
            raise ValueError("component family dynamic load_tests source resolution is not observed")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "load_tests":
            raise ValueError("component family load_tests source resolution is not observed")
        if (
            isinstance(node, ast.Name)
            and node.id == "load_tests"
            and isinstance(node.ctx, (ast.Store, ast.Del))
            and id(node) not in none_targets
        ):
            raise ValueError("component family load_tests source resolution is not observed")
        if isinstance(node, ast.Attribute) and node.attr == "load_tests" and isinstance(node.ctx, (ast.Store, ast.Del)):
            raise ValueError("component family load_tests source resolution is not observed")
        if isinstance(node, ast.alias) and (node.asname or node.name) == "load_tests":
            raise ValueError("component family load_tests source resolution is not observed")
    return []


def _component_contexts(arguments, root, tree):
    selected, families, packages, index = ".", [], [], 0
    while index < len(arguments):
        word = arguments[index]
        if word in ("-v", "--verbose", "-q", "--quiet", "-f", "--failfast"):
            index += 1
        elif word == "-k":
            if index + 1 >= len(arguments):
                raise ValueError("component test selector has no value")
            index += 2
        elif word == "--root":
            if index + 1 >= len(arguments):
                raise ValueError("component test root has no value")
            selected, index = arguments[index + 1], index + 2
        elif word in ("--components", "--repos"):
            kind = word.removeprefix("--")
            members = []
            index += 1
            while index < len(arguments) and not arguments[index].startswith("-"):
                members.append(arguments[index])
                index += 1
            families.append((kind, members))
        elif word == "--package-family":
            group = []
            index += 1
            while index < len(arguments) and not arguments[index].startswith("-"):
                group.append(arguments[index])
                index += 1
            if not group:
                raise ValueError("component package family has no folder")
            packages.append((group[0], group[1:]))
        else:
            raise ValueError(f"component collector argument is not observed: {word}")
    start = (root / selected).resolve()
    if not start.is_relative_to(tree):
        raise ValueError("component collector root resolves outside its owning copy")
    excluded = [(root / kind).resolve() for kind, _members in families]
    excluded.extend((root / folder).resolve() for folder, _members in packages)
    contexts = []
    if start.is_dir():
        paths = (start, root / "src", root)
        contexts.append((paths, _python_test_files(start, excluded), ()))
        if selected == ".":
            for name in ("tests", "test"):
                markerless = root / name
                if markerless.is_dir() and not (markerless / "__init__.py").is_file():
                    contexts.append(((markerless, root / "src", root), _python_test_files(markerless), ()))
    for kind, members in [*families, *packages]:
        family = (root / kind).resolve()
        if not family.is_relative_to(tree):
            raise ValueError("component family resolves outside its owning copy")
        parent_init = family / "__init__.py"
        if parent_init.is_file():
            _component_parent_errors(parent_init)
            contexts.append(((family, family / "src", root), (), (parent_init.resolve(),)))
        for member in members:
            directory = (family / member).resolve()
            if not directory.is_relative_to(family):
                raise ValueError("component member resolves outside its family")
            files = _python_test_files(directory, namespace=True) if directory.is_dir() else []
            sources = []
            for path in files:
                parent = path.parent
                while parent != directory and parent.is_relative_to(directory):
                    marker = parent / "__init__.py"
                    if marker.is_file():
                        sources.append(marker.resolve())
                    parent = parent.parent
            member_init = directory / "__init__.py"
            if member_init.is_file():
                sources.append(member_init.resolve())
            contexts.append(((directory, directory / "src", root), files, tuple(dict.fromkeys(sources))))
    return contexts


def _python(request):
    invocation = python_tests.parse(
        python_tests.verbose_unittest(request["command"]),
        include_owned=True,
        owned_directory=request.get("observer_root"),
    )
    if invocation is None or invocation.kind not in ("pytest", "unittest"):
        return [], ["the Python command is not a literal pytest or unittest invocation"]
    kind, arguments = invocation.kind, list(invocation.arguments)
    environment = _python_environment(invocation.prefix)
    root = Path(request["root"])
    tree = Path(request["tree"]).resolve()
    dependencies = _dependency_roots()
    site_paths = _site_paths()
    observations = [{"kind": "python_root", "path": str(root.resolve()), "role": "root"}]
    errors, startup_observations = _python_startup_errors(
        dependencies, request.get("observer_root"), workspace=request.get("workspace")
    )
    observations.extend(startup_observations)
    # Launching the probe by script path prepends its own directory (such as <label>.source-runtime) at
    # sys.path[0] and pre-imports PROBE_FILES into sys.modules (#4587). Strip both before simulating the target.
    probe_dir = Path(__file__).resolve().parent
    if not sys.flags.safe_path and sys.path and Path(sys.path[0]).resolve() == probe_dir:
        sys.path.pop(0)
    for loaded_name, loaded_module in list(sys.modules.items()):
        loaded_file = getattr(loaded_module, "__file__", None)
        if (
            loaded_name != "__main__"
            and isinstance(loaded_file, str)
            and Path(loaded_file).resolve().parent == probe_dir
        ):
            del sys.modules[loaded_name]
    queue, seen = [], set()
    observed_contexts = set()
    context_targets = {}
    context_mutations = {}
    target_paths = set()
    # The modules earlier resolutions imported, kept per exact import path. find_spec("a.b") imports
    # package "a" to read its __path__, so starting every resolution from the probe's own modules
    # imported a dependency again for each of its submodules a test names: 20 resolutions of a FastAPI
    # project spent over a second re-importing fastapi, after every proof and mutant run. A resolution
    # under the same path now starts from the modules the earlier ones left, as the test run itself
    # does; one under another path never sees them, and an import that failed or changed the path
    # leaves nothing behind, so each answer is the one a fresh import under that path gives.
    imported_by_path: dict[tuple[str, ...], dict] = {}
    if kind == "pytest":
        if environment.get("PYTEST_ADDOPTS") or environment.get("PYTEST_PLUGINS"):
            errors.append("pytest environment options are not observed")
        elif not environment.get("PYTEST_DISABLE_PLUGIN_AUTOLOAD"):
            # Autoloaded plugins are installed dependencies, pytest's own trust class: their
            # files are dependency custody (phase 2 of #4152), recorded so a plugin that would
            # resolve into the live workspace still shows as the leak it is.
            for row in importlib.metadata.entry_points(group="pytest11"):
                name = str(row.value).partition(":")[0].strip()
                if not name:
                    continue
                try:
                    spec = importlib.util.find_spec(name)
                except (ImportError, ValueError):
                    spec = None
                for value in _origins(spec):
                    observations.append({"kind": "python_module", "name": name, "path": value, "role": "dependency"})

    def imports(text, filename, inherited=()):
        try:
            parsed = ast.parse(text, filename=filename)
        except (SyntaxError, ValueError) as error:
            errors.append(f"Python source could not be parsed: {filename}: {error}")
            return [], []
        try:
            own_paths = _python_import_paths(parsed, filename)
            if own_paths and Path(filename).resolve() not in target_paths:
                raise ValueError("cross-module sys.path mutation is not observed")
        except (ValueError, IndexError, OSError) as error:
            errors.append(f"Python import-path mutation is not observed: {filename}: {error}")
            own_paths = []
        found = []
        active = list(inherited)
        for statement in parsed.body:
            mutation = _python_path_mutation(statement, filename)
            if mutation is not None:
                active.append(mutation)
            for node in ast.walk(statement):
                if isinstance(node, ast.Call):
                    target = node.func
                    name = (
                        target.id
                        if isinstance(target, ast.Name)
                        else target.attr
                        if isinstance(target, ast.Attribute)
                        else ""
                    )
                    if name in {"__import__", "exec", "eval"}:
                        errors.append(f"Python dynamic source resolution is not observed: {filename}: {name}")
                if isinstance(node, ast.Import):
                    found.extend((alias.name, 0, tuple(active)) for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    found.append((node.module or "", node.level, tuple(active)))
        return found, own_paths

    def observe_file(path, role, inherited=(), search_paths=()):
        path = path.resolve()
        # A file reached again through its own import repeats its sys.path insert. Imports resolve from the first
        # entry for each directory, so the context is that path, not the list of edits that built it.
        effective = sys.path[:]
        for method, index, directory in inherited:
            if method == "insert":
                effective.insert(index, str(directory))
            else:
                effective.append(str(directory))
        context = (path, tuple(dict.fromkeys(effective)), tuple(search_paths))
        if context in observed_contexts:
            return
        try:
            observed_contexts.add(context)
            data = path.read_bytes()
            try:
                encoding, _ = tokenize.detect_encoding(BytesIO(data).readline)
                text = data.decode(encoding, errors="replace")
            except (SyntaxError, UnicodeError, LookupError):
                text = data.decode("utf-8", errors="replace")
        except OSError:
            errors.append(f"Python source could not be observed: {path}")
            return
        observations.append(
            {"kind": "python_test" if role == "test" else "python_source", "path": str(path), "role": role}
        )
        if request.get("workspace") and request["workspace"] in text:
            errors.append(f"Python {role} names the live workspace directly: {path}")
        if "PYTHONPATH" in text or "addsitedir" in text or "pytest_plugins" in text:
            errors.append(f"Python import-path mutation is not observed: {path}")
        found, paths = imports(text, str(path), inherited)
        if role == "test" and found:
            context_targets[tuple(search_paths)] = context_targets.get(tuple(search_paths), 0) + 1
        if paths:
            mutations = context_mutations.setdefault(tuple(search_paths), {})
            mutations[path] = tuple((method, index, str(directory.resolve())) for method, index, directory in paths)
        for _method, _index, directory in paths:
            observations.append({"kind": "python_root", "path": str(directory), "role": "root"})
        queue.extend((name, level, path, paths, search_paths) for name, level, paths in found)

    def resolve(name, level=0, context=None, paths=(), search_paths=()):
        def selector_module():
            if context is not None:
                return None
            parts = name.split(".")
            for end in range(len(parts) - 1, 0, -1):
                module = ".".join(parts[:end])
                if root.joinpath(*parts[:end]).with_suffix(".py").is_file():
                    return module
            return None

        if level and context is not None:
            base = Path(context).parent
            for _ in range(level - 1):
                base = base.parent
            candidate = base.joinpath(*name.split(".")) if name else base
            source = candidate if candidate.suffix == ".py" else candidate / "__init__.py"
            if source.is_file():
                path = source.resolve()
                observations.append({"kind": "python_module", "name": name, "path": str(path), "role": "source"})
                observe_file(path, "source", paths, search_paths)
            elif candidate.is_dir():
                path = candidate.resolve()
                observations.append({"kind": "python_module", "name": name, "path": str(path), "role": "source"})
                for member in sorted(path.rglob("*.py")):
                    observe_file(member, "source", paths, search_paths)
            else:
                observations.append({"kind": "python_module", "name": name, "path": None, "role": "source"})
            return
        key = (
            name,
            tuple((method, index, str(directory)) for method, index, directory in paths),
            tuple(str(directory) for directory in search_paths),
        )
        if not name or key in seen:
            return
        seen.add(key)
        original_path = sys.path[:]
        original_modules = sys.modules.copy()
        resolved_name = name
        try:
            for method, index, directory in paths:
                if method == "insert":
                    sys.path.insert(index, str(directory))
                else:
                    sys.path.append(str(directory))
            import_path = tuple(sys.path)
            if (earlier := imported_by_path.get(import_path)) is not None:
                sys.modules.clear()
                sys.modules.update(earlier)
            try:
                spec = importlib.util.find_spec(name)
            except ModuleNotFoundError:
                spec = None
                if (module := selector_module()) is not None:
                    resolved_name = module
                    spec = importlib.util.find_spec(module)
                    if spec is None:
                        errors.append(f"Python module resolution failed for {name}")
                        return
                else:
                    raise
            if tuple(sys.path) == import_path:
                imported_by_path[import_path] = sys.modules.copy()
        except (Exception, SystemExit) as error:
            errors.append(f"Python module resolution failed for {name}: {error}")
            return
        finally:
            sys.path[:] = original_path
            sys.modules.clear()
            sys.modules.update(original_modules)
        origins = _origins(spec)
        if not origins:
            observations.append({"kind": "python_module", "name": name, "path": None, "role": "source"})
            return
        for value in origins:
            path = Path(value).resolve()
            found = Path(os.path.normpath(os.path.abspath(value)))
            dependency = any(path.is_relative_to(directory) for directory in dependencies) or any(
                found.is_relative_to(directory) for directory in site_paths
            )
            role = "dependency" if dependency else "source"
            observations.append({"kind": "python_module", "name": resolved_name, "path": str(path), "role": role})
            if role != "source" or not path.is_relative_to(tree):
                continue
            # A namespace package has no __init__.py: its portions' own files are what it loads.
            if path.suffix == ".py":
                files = [path]
            else:
                marker = path / "__init__.py"
                files = [marker] if marker.is_file() else sorted(path.rglob("*.py"))
            if resolved_name != name and path.suffix == ".py":
                target_paths.add(path)
            for source in files:
                observe_file(source, "source", paths, search_paths)

    pytest_file_patterns = None
    if kind == "pytest":
        pytest_root, inicfg, setup_errors = _pytest_setup(arguments, root)
        errors.extend(setup_errors)
        configured_addopts = inicfg("addopts") if inicfg is not None else []
        if isinstance(configured_addopts, str):
            try:
                arguments = [*shlex.split(configured_addopts), *arguments]
            except ValueError as error:
                errors.append(f"pytest addopts could not be parsed: {error}")
        if plugins := _pytest_plugins(arguments):
            errors.append("pytest plugin source resolution is not observed: " + ", ".join(plugins))
        if configured_addopts:
            pytest_root, inicfg, setup_errors = _pytest_setup(arguments, root)
            errors.extend(setup_errors)
        if inicfg is not None:
            patterns = inicfg("python_files")
            pytest_file_patterns = shlex.split(patterns) if isinstance(patterns, str) else patterns
        if pytest_root is not None:
            observations.append({"kind": "pytest_rootdir", "path": str(pytest_root), "role": "root"})
            values = inicfg("pythonpath") or ()
            if isinstance(values, str):
                values = [values]
            for value in values:
                path = (pytest_root / value).resolve()
                observations.append({"kind": "pytest_pythonpath", "path": str(path), "role": "root"})
                sys.path.insert(0, str(path))

    sys.path.insert(0, str(root))
    if invocation.script:
        contexts = _component_contexts(arguments, root, tree)
        target_paths = {path.resolve() for _paths, files, _sources in contexts for path in files}
        for paths, files, sources in contexts:
            search_paths = tuple(Path(path).resolve() for path in paths)
            inherited = tuple(("insert", index, path) for index, path in enumerate(search_paths))
            for path in search_paths:
                observations.append({"kind": "python_root", "path": str(path), "role": "root"})
            for path in sources:
                observe_file(path, "source", inherited, search_paths)
            for path in files:
                observe_file(path, "test", inherited, search_paths)
    else:
        targets, selected_dirs, dir_conftests = _python_targets(
            arguments,
            kind,
            root,
            file_patterns=pytest_file_patterns,
            skip_roots=(*dependencies, *site_paths),
            tree=tree,
        )
        for directory in selected_dirs:
            if not directory.is_relative_to(tree):
                observations.append({"kind": "python_test", "path": str(directory), "role": "test"})
        target_paths = {path.resolve() for _name, path in targets if path is not None}
        for name, path in targets:
            context = path
            scoped = (("insert", 0, path.parent),) if path is not None and "." not in name else ()
            if path is not None:
                observe_file(path, "test")
            elif "." in name:
                candidate = root.joinpath(*name.split(".")).with_suffix(".py")
                if candidate.is_file():
                    target_paths.add(candidate.resolve())
                    observe_file(candidate, "test")
                    context = candidate
            resolve(name, context=str(context) if context is not None else None, paths=scoped)
        if kind == "pytest":
            conftests = set(dir_conftests)
            starts = [root, *selected_dirs, *(path.parent for _name, path in targets if path is not None)]
            for start in starts:
                directory = start.resolve()
                while directory.is_relative_to(tree):
                    candidate = directory / "conftest.py"
                    if candidate.is_file():
                        conftests.add(candidate.resolve())
                    if directory == tree:
                        break
                    directory = directory.parent
            for path in sorted(conftests):
                observe_file(path, "test")
    for context, count in context_targets.items():
        mutations = context_mutations.get(context, {})
        if count > 1 and mutations and (len(mutations) != count or len(set(mutations.values())) != 1):
            errors.append("cross-module Python import-path mutation is not observed")
    while queue:
        entry = queue.pop(0)
        resolve(*entry)
    return observations, errors


def main():
    request = json.loads(Path(sys.argv[1]).read_text())
    try:
        if request["framework"] == "go":
            observations, errors = _go(request)
        elif request["framework"] == "node":
            observations, errors = _node(request)
        else:
            observations, errors = _python(request)
    except (Exception, SystemExit) as error:
        observations, errors = [], [f"source-resolution probe failed: {type(error).__name__}: {error}"]
    _write(request["capture"], {"observations": observations, "errors": errors})


if __name__ == "__main__":
    main()
