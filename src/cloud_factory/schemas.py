"""Check a document against its published schema and explain problems in plain words."""
import json
import re
from functools import lru_cache
from importlib import resources

from jsonschema import Draft202012Validator, FormatChecker, ValidationError, validators
from jsonschema.exceptions import SchemaError

from .errors import SpecError

# kind -> schema file. `company` is the company's own partial file, `effective` the combined result.
_FILES = {
    "company": "company", "effective": "company", "request": "request",
    "handoff": "handoff", "app": "app", "catalog-item": "catalog-item",
    "approvals": "approvals",
}
CLOUDS = ("azure", "aws", "gcp")
# The name of a catalog item. Match it in full.
ITEM_NAME = re.compile(rf"({'|'.join(CLOUDS)})/[a-z]([a-z0-9-]*[a-z0-9])?")
_COMPANY_FILE_REQUIRES = ["schema", "factory_version", "company", "cloud"]


def _pattern(validator, pattern, instance, schema):
    # Python's `$` also matches before a final newline; JSON Schema's does not.
    before = pattern[:-1]
    escaped = (len(before) - len(before.rstrip("\\"))) % 2  # `\$` is a literal dollar sign
    if pattern.endswith("$") and not escaped:
        pattern = before + r"\Z"
    if instance == "" and schema.get("minLength"):
        return  # already reported as empty
    if validator.is_type(instance, "string") and not re.search(pattern, instance):
        yield ValidationError(f"{instance!r} does not match {pattern!r}")


_Validator = validators.extend(Draft202012Validator, {"pattern": _pattern})
# JSON Schema takes 14.0 for a whole number. An approval must name its state exactly.
_ExactValidator = validators.extend(_Validator, type_checker=_Validator.TYPE_CHECKER.redefine(
    "integer", lambda checker, value: type(value) is int))


def _without_required(node):
    """Let maps be partly filled. Entries inside lists (`items`) keep their required fields."""
    if isinstance(node, dict):
        return {key: value if key == "items" else _without_required(value)
                for key, value in node.items() if key != "required"}
    return node


def _company_file_schema(schema):
    """Derive the schema of a company's own file from the effective one."""
    relaxed = _without_required({key: value for key, value in schema.items() if key != "allOf"})
    relaxed["required"] = _COMPANY_FILE_REQUIRES
    approved = relaxed["properties"]["catalog"]["properties"]["approved"]
    # `false` means "not approved".
    approved["additionalProperties"] = {
        "if": {"type": "boolean"},
        "then": {"const": False},
        "else": approved["additionalProperties"],
    }
    return relaxed


def load_schema(name: str) -> dict:
    """The published schema `name`, such as company."""
    file = resources.files(__package__).joinpath(f"data/schemas/{name}.v1.json")
    return json.loads(file.read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def _validator(kind):
    schema = load_schema(_FILES[kind])
    if kind == "company":
        schema = _company_file_schema(schema)
    validator = _ExactValidator if kind == "approvals" else _Validator
    return validator(schema, format_checker=FormatChecker(["date"]))


def _join(parts):
    path = ""
    for part in parts:
        if isinstance(part, int):
            path += f"[{part}]"
        else:
            path += f".{part}" if path else str(part)
    return path


def _wrong_type(expected, value):
    wanted = [expected] if isinstance(expected, str) else expected
    if value is None:
        return "is empty; give it a value or remove the line"
    if "string" in wanted and isinstance(value, bool):
        return f"was read as true/false ({str(value).lower()}), not as text; put it in quotes"
    if "string" in wanted and isinstance(value, (int, float)):
        return f"was read as a number ({value}), not as text; put it in quotes"
    words = {
        "string": "text", "boolean": "true or false", "array": "a list",
        "object": "a set of named settings", "integer": "a whole number", "number": "a number",
        "null": "empty",
    }
    return "must be " + " or ".join(words[name] for name in wanted)


def _explain(error, prefix=()):
    """Turn one schema error into `path: message` lines. `prefix` leads to the checked value."""
    path = [*prefix, *error.absolute_path]
    keyword, limit, value = error.validator, error.validator_value, error.instance
    custom = error.schema.get("x-message") if isinstance(error.schema, dict) else None

    if "propertyNames" in error.absolute_schema_path:
        path.append(value)  # the error is about the name itself
    if keyword == "required":
        return [f"{_join(path + [name])}: is required but missing"
                for name in limit if name not in value]
    if keyword == "additionalProperties":
        known = error.schema.get("properties", {})
        return [f"{_join(path + [name])}: is not a known setting; check the spelling or remove it"
                for name in value if name not in known]

    if custom and keyword in ("pattern", "not"):
        message = custom
        if keyword == "pattern" and value.strip():
            message = f"{custom} (got {json.dumps(value)})"
    elif keyword == "type":
        message = _wrong_type(limit, value)
    elif keyword == "enum":
        message = "must be one of: " + ", ".join(str(choice) for choice in limit)
    elif keyword == "const":
        message = f"must be {json.dumps(limit)}"
    elif keyword == "format":
        message = "must be a real date written as YYYY-MM-DD"
    elif keyword == "minLength" and limit == 1:
        message = "must not be empty"
    elif keyword == "maxLength":
        message = f"must be at most {limit} characters"
    elif keyword == "maxItems":
        message = f"must list at most {limit} entries"
    elif keyword in ("minItems", "minProperties") and limit == 1:
        message = "must list at least one entry"
    elif keyword == "uniqueItems":
        message = "lists the same entry twice"
    else:
        message = error.message
    return [f"{_join(path) or 'spec'}: {message}"]


def _settings_problems(doc):
    """A catalog item's `settings` must itself be a usable JSON Schema."""
    settings = doc.get("settings")
    if not isinstance(settings, dict):
        return []
    try:
        Draft202012Validator.check_schema(settings)
    except SchemaError as error:
        path = _join(["settings", *error.absolute_path])
        return [f"{path}: is not valid JSON Schema ({error.message})"]
    return []


def value_problems(value, schema: dict, path: list) -> list[str]:
    """Every problem with `value` under a schema that is not one of the published kinds.

    Used for a catalog item's settings. `path` leads to `value`, such as ["use", 0, "settings"].
    """
    checker = _Validator(schema, format_checker=FormatChecker(["date"]))
    return [line for error in checker.iter_errors(value) for line in _explain(error, path)]


def validate(doc: dict, kind: str) -> None:
    """Raise SpecError listing every problem with `doc`.

    `kind` is one of company, effective, request, handoff, app, catalog-item, approvals.
    """
    if kind not in _FILES:
        raise ValueError(f"unknown kind of document: {kind}")
    if not isinstance(doc, dict):
        raise SpecError(["spec: must be a set of named settings"])
    problems = [line for error in _validator(kind).iter_errors(doc) for line in _explain(error)]
    if kind == "catalog-item":
        problems += _settings_problems(doc)
    if problems:
        raise SpecError(list(dict.fromkeys(problems)))
