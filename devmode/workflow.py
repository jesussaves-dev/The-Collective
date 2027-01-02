"""Workflow templates compile to validated contracts. See docs/DEVMODE.md."""

import copy
import json
import re
from pathlib import Path

from . import DevError
from .contract import validate as _validate_contract

__all__ = ["compile_workflow", "load_builtin", "builtin_names"]

_PARAM_TYPES = ("string", "path", "paths", "argv", "sha", "integer")
_INLINE_TYPES = ("string", "path", "sha", "integer")
_PARAM_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
_PLACEHOLDER_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_-]*)\}")
_SHA_RE = re.compile(r"[0-9a-fA-F]{40}")
_GLOB_CHARS = set("*?[]{}")
_DIR = Path(__file__).resolve().parent / "workflows"


def _fail(field, message):
    raise DevError("workflow", f"{field}: {message}")


def _has_control(value):
    return any(ord(ch) < 32 or 127 <= ord(ch) < 160 for ch in value)


def _path_param_ok(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 2000:
        return False
    if "\\" in value or _has_control(value) or any(ch in _GLOB_CHARS for ch in value):
        return False
    if value.startswith("/"):
        return False
    core = value[:-1] if value.endswith("/") else value
    if not core or core.endswith("/"):
        return False
    return all(part not in ("", ".", "..") and part.lower() != ".git" for part in core.split("/"))


def _validate_param_value(name, ptype, value):
    field = f"params.{name}"
    if ptype == "string":
        if not isinstance(value, str):
            _fail(field, "must be a string")
        return value
    if ptype == "path":
        if not _path_param_ok(value):
            _fail(field, "must be a POSIX path in normal form")
        return value
    if ptype == "paths":
        if not isinstance(value, list) or any(not _path_param_ok(item) for item in value):
            _fail(field, "must be a list of POSIX paths in normal form")
        return list(value)
    if ptype == "argv":
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            _fail(field, "must be a list of strings")
        if any(_has_control(item) for item in value):
            _fail(field, "must not contain control characters")
        return list(value)
    if ptype == "sha":
        if not isinstance(value, str) or not _SHA_RE.fullmatch(value):
            _fail(field, "must be 40 hex characters")
        return value.lower()
    if ptype == "integer":
        if type(value) is not int:
            _fail(field, "must be an integer")
        return value
    _fail(field, f"unknown parameter type {ptype!r}")


def _validate_template(template):
    if not isinstance(template, dict):
        _fail("template", "must be an object")
    extra = sorted(set(template) - {"version", "name", "description", "params", "contract"})
    if extra:
        _fail("template", f"unknown field {extra[0]!r}")
    if "version" in template and (type(template["version"]) is not int or template["version"] != 1):
        _fail("template.version", "must be integer 1")
    if "name" not in template:
        _fail("template.name", "is required")
    name = template["name"]
    if not isinstance(name, str) or not name.strip() or len(name) > 2000 or _has_control(name):
        _fail("template.name", "must be a non-empty string without control characters")
    if "description" in template:
        description = template["description"]
        cleaned = description.replace("\n", "").replace("\t", "") if isinstance(description, str) else ""
        if not isinstance(description, str) or len(description) > 2000 or _has_control(cleaned):
            _fail("template.description", "must be a string of at most 2000 characters")
    if "contract" not in template:
        _fail("template.contract", "is required")
    if not isinstance(template["contract"], dict):
        _fail("template.contract", "must be an object")
    params_raw = template.get("params", {})
    if not isinstance(params_raw, dict):
        _fail("template.params", "must be an object")
    specs = {}
    for pname, pspec in params_raw.items():
        field = f"template.params.{pname}"
        if not isinstance(pname, str) or not _PARAM_NAME_RE.fullmatch(pname):
            _fail("template.params", f"invalid parameter name {pname!r}")
        if not isinstance(pspec, dict):
            _fail(field, "must be an object")
        extra_spec = sorted(set(pspec) - {"type", "required", "default"})
        if extra_spec:
            _fail(field, f"unknown field {extra_spec[0]!r}")
        if "type" not in pspec:
            _fail(f"{field}.type", "is required")
        ptype = pspec["type"]
        if ptype not in _PARAM_TYPES:
            _fail(f"{field}.type", f"must be one of {', '.join(_PARAM_TYPES)}")
        if "required" in pspec and type(pspec["required"]) is not bool:
            _fail(f"{field}.required", "must be a boolean")
        has_default = "default" in pspec
        default = _validate_param_value(pname, ptype, pspec["default"]) if has_default else None
        specs[pname] = {
            "type": ptype,
            "required": pspec.get("required", not has_default),
            "has_default": has_default,
            "default": copy.deepcopy(default),
        }
    return specs


def compile_workflow(template, params):
    """Compile a template with parameters in one substitution pass to a validated contract."""
    specs = _validate_template(template)
    if not isinstance(params, dict):
        _fail("params", "must be an object")
    supplied = {}
    for pname, value in params.items():
        if pname not in specs:
            _fail(f"params.{pname}", "unknown parameter")
        supplied[pname] = _validate_param_value(pname, specs[pname]["type"], value)
    effective = {}
    for pname, spec in specs.items():
        if pname in supplied:
            effective[pname] = supplied[pname]
        elif spec["has_default"]:
            effective[pname] = copy.deepcopy(spec["default"])

    referenced = set()

    def resolve(name, ctx):
        referenced.add(name)
        if name not in specs:
            _fail(ctx, f"unknown parameter {name!r}")
        if name not in effective:
            _fail(ctx, f"missing parameter {name!r}")
        return effective[name]

    def transform_string(text, ctx):
        match = _PLACEHOLDER_RE.fullmatch(text)
        if match:
            return copy.deepcopy(resolve(match.group(1), ctx))
        if "${" not in text:
            return text
        start = text.find("${")
        while start != -1:
            if not _PLACEHOLDER_RE.match(text, start):
                _fail(ctx, "malformed placeholder")
            start = text.find("${", start + 2)

        def replace(found):
            name = found.group(1)
            value = resolve(name, ctx)
            if specs[name]["type"] not in _INLINE_TYPES:
                _fail(ctx, f"parameter {name!r} of type {specs[name]['type']!r} cannot be used inside a longer string")
            return str(value)

        # re.sub does not rescan replacements, so substituted "${...}" text stays literal.
        return _PLACEHOLDER_RE.sub(replace, text)

    def transform(node, ctx):
        if isinstance(node, str):
            return transform_string(node, ctx)
        if isinstance(node, list):
            return [transform(item, ctx) for item in node]
        if isinstance(node, dict):
            out = {}
            for key, value in node.items():
                if not isinstance(key, str):
                    _fail(ctx, "keys must be strings")
                new_key = transform_string(key, ctx)
                if not isinstance(new_key, str):
                    _fail(ctx, f"substituted key for {key!r} must be a string")
                if new_key in out:
                    _fail(ctx, f"duplicate key {new_key!r} after substitution")
                out[new_key] = transform(value, f"{ctx}.{key}")
            return out
        return node

    compiled = transform(template["contract"], "contract")
    for pname in supplied:
        if pname not in referenced:
            _fail(f"params.{pname}", "unused parameter")
    for pname in specs:
        if pname not in referenced:
            _fail(f"template.params.{pname}", "unused parameter")
    return _validate_contract(compiled)


def builtin_names():
    """Sorted names of the JSON templates shipped in devmode/workflows/."""
    if not _DIR.is_dir():
        return []
    return sorted(path.stem for path in _DIR.glob("*.json") if path.is_file())


def load_builtin(name):
    """Load and return a copy of a builtin workflow template by name."""
    if not isinstance(name, str) or name not in builtin_names():
        _fail("name", f"unknown builtin workflow {name!r}")
    path = _DIR / f"{name}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        _fail("name", f"builtin workflow {name!r} cannot be loaded: {exc}")
    _validate_template(data)
    return copy.deepcopy(data)
