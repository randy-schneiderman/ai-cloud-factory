"""Read catalog items from a company's clones and check a catalog."""
import copy
import os
import re
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path

from .documents import load_yaml, parse_yaml
from .errors import SpecError
from .schemas import CLOUDS, ITEM_NAME, validate, value_problems

# Folder -> tier, lowest tier first. An item may only use items of an earlier tier.
_TIER_FOLDERS = {"modules": "module", "solutions": "solution", "blueprints": "blueprint"}
_TIERS = list(_TIER_FOLDERS.values())
# Terraform gives these a meaning of its own, or refuses them as variable names, or the factory
# fills them in.
_RESERVED_SETTINGS = ("source", "version", "providers", "count", "for_each", "depends_on",
                      "context", "lifecycle", "locals", "provider",
                      "ignore_nested_deprecations")
# Matched in full, like ITEM_NAME, so neither can be read by git as an option or lead out of the
# item's folder.
_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
# Setting and output names are written into Terraform as argument and attribute names.
_TERRAFORM_NAME = re.compile(r"[a-z][a-z0-9_]*")
# Settings are copied into the handoff file, so they cannot point anywhere, even at themselves.
_REFERENCE_KEYWORDS = ("$ref", "$dynamicRef", "$recursiveRef", "$defs", "$id", "$anchor",
                       "$dynamicAnchor", "$recursiveAnchor")
# All that the top level of `settings` may hold. A condition between settings would stop being
# enforced as soon as one of them took another item's output.
_TOP_KEYWORDS = ("type", "properties", "required", "additionalProperties", "title",
                 "description")
# All that the schema of one setting may hold, at any depth. Every one is enforced, apart from the
# annotations at the end. A keyword outside this list, such as a misspelled one, would be skipped
# without a word. multipleOf is left out because it can overflow.
_SETTING_KEYWORDS = (
    "type", "enum", "const",
    "minLength", "maxLength", "pattern", "format",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
    "items", "prefixItems", "minItems", "maxItems", "uniqueItems",
    "properties", "required", "additionalProperties", "propertyNames", "minProperties",
    "maxProperties",
    "anyOf", "allOf", "oneOf", "not", "if", "then", "else",
    "title", "description", "default", "examples")
# Keywords that are skipped for any other kind of value: (the types that have them, keywords).
_KEYWORDS_OF_A_KIND = (
    (("string",), ("minLength", "maxLength", "pattern", "format")),
    (("number", "integer"), ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")),
    (("array",), ("items", "prefixItems", "minItems", "maxItems", "uniqueItems")),
    (("object",), ("properties", "required", "additionalProperties", "propertyNames",
                   "minProperties", "maxProperties")),
)
# The JSON Schema keywords that hold further schemas: one, a list, or a map of name to schema.
_ONE_SCHEMA = ("additionalProperties", "items", "contains", "not", "if", "then", "else",
               "propertyNames", "unevaluatedItems", "unevaluatedProperties", "contentSchema")
_LIST_OF_SCHEMAS = ("allOf", "anyOf", "oneOf", "prefixItems")
_MAP_OF_SCHEMAS = ("properties", "patternProperties", "dependentSchemas")


@dataclass(frozen=True)
class CatalogItem:
    item: str
    tier: str
    version: str
    path: str  # folder inside the catalog repository
    fits: str
    source_url: str
    needs_network: bool
    outputs: tuple[str, ...]
    settings: dict
    locked: dict
    notes: tuple[str, ...] = ()  # what a team must know that the settings do not say


# ---- rules for one item.yaml, shared by load_item and check_catalog ----

def _pattern_faults(pattern):
    """What makes a pattern accept more than it says.

    Only a final `$` is checked strictly: elsewhere Python lets a newline follow it. An inline
    flag changes how the rest is read, and \\d, \\w, \\s and \\b follow non-ASCII characters too.
    """
    faults, index, in_class = {}, 0, False
    while index < len(pattern):
        char = pattern[index]
        if char == "\\":
            index += 1
            if pattern[index:index + 1].lower() in ("d", "w", "s"):
                faults[f"\\{pattern[index]} also matches non-ASCII characters; write out the "
                       "ones you mean, such as [0-9], [A-Za-z0-9_] or [ \\t]"] = None
            elif pattern[index:index + 1].lower() == "b":
                faults[f"\\{pattern[index]} counts non-ASCII letters as part of a word; write "
                       "out the characters that may come next"] = None
        elif in_class:
            in_class = char != "]"
        elif char == "[":
            in_class = True
            # A `]` that comes first, also after `^`, is one of the characters.
            index += pattern[index + 1:index + 2] == "^"
            index += pattern[index + 1:index + 2] == "]"
        elif pattern.startswith("(?#", index):  # a comment
            end = pattern.find(")", index)
            index = len(pattern) if end < 0 else end
        elif pattern.startswith("(?", index) and pattern[index + 2:index + 3] in tuple("aiLmsux-"):
            faults["inline flags such as (?i) are not allowed"] = None
        elif char == "$" and index != len(pattern) - 1:
            faults["`$` may only be the last character; group the choices, as in ^(a|b)$"] = None
        index += 1
    return list(faults)


def _type_problems(schema, path):
    """Find keywords with no `type` beside them that makes them apply."""
    declared = schema.get("type")
    declared = declared if isinstance(declared, list) else [declared]
    return [f"{path}.{key}: only applies to some values; add `type: {' or '.join(types)}` "
            "beside it"
            for types, keywords in _KEYWORDS_OF_A_KIND if not any(t in declared for t in types)
            for key in keywords if key in schema]


def _keyword_problems(schema, path, top=True):
    """Find rules that would not be fully enforced, in this schema and the ones inside it.

    Only schemas are searched, not setting names or values. The keywords of the top level are
    checked by _settings_problems.
    """
    if not isinstance(schema, dict):
        return []
    problems = []
    for key in schema:
        if key in _REFERENCE_KEYWORDS:
            problems.append(f"{path}.{key}: is not allowed; write the setting out in full")
        elif not top and key not in _SETTING_KEYWORDS:
            problems.append(f"{path}.{key}: the keyword {key} is not allowed; "
                            "check the spelling or remove it")
    if not top:
        problems += _type_problems(schema, path)
        problems += [f"{path}.{key}: does nothing without `if`; add one or remove {key}"
                     for key in ("then", "else") if key in schema and "if" not in schema]
        if "format" in schema and schema["format"] != "date":
            problems.append(f"{path}.format: only date is checked; use pattern instead")
        if isinstance(schema.get("pattern"), str):
            problems += [f"{path}.pattern: {fault}" for fault in _pattern_faults(schema["pattern"])]
    children = [(f"{path}.{key}", schema[key]) for key in _ONE_SCHEMA if key in schema]
    for key in _LIST_OF_SCHEMAS:
        if isinstance(schema.get(key), list):
            children += [(f"{path}.{key}[{index}]", child)
                         for index, child in enumerate(schema[key])]
    for key in _MAP_OF_SCHEMAS:
        if isinstance(schema.get(key), dict):
            children += [(f"{path}.{key}.{name}", child) for name, child in schema[key].items()]
    return problems + [problem for where, child in children
                       for problem in _keyword_problems(child, where, top=False)]


def _settings_problems(settings):
    """Unknown settings must be an error, no setting may take a reserved name, and every
    rule must be one that is enforced."""
    problems = []
    if settings.get("type") != "object":
        problems.append("settings.type: must be object")
    if settings.get("additionalProperties") is not False:
        problems.append("settings.additionalProperties: must be false, "
                        "so that unknown settings are rejected")
    # Reference keywords are reported below, with their own advice.
    problems += [f"settings.{key}: is not allowed here; put rules inside one setting's own schema"
                 for key in settings
                 if key not in _TOP_KEYWORDS and key not in _REFERENCE_KEYWORDS]
    properties = settings.get("properties")
    if isinstance(properties, dict):
        problems += [f"settings.properties.{name}: {name} is a reserved name; rename the setting"
                     for name in properties if name in _RESERVED_SETTINGS]
    return problems + _keyword_problems(settings, "settings")


def _name_problems(doc):
    """Setting and output names Terraform could not take, or would read as something else."""
    named = []
    settings = doc.get("settings")
    if isinstance(settings, dict) and isinstance(settings.get("properties"), dict):
        named += [(f"settings.properties.{name}", name) for name in settings["properties"]]
    if isinstance(doc.get("outputs"), list):
        named += [(f"outputs[{index}]", name) for index, name in enumerate(doc["outputs"])]
    return [f"{path}: {name!r} must start with a lower-case letter and use only lower-case "
            "letters, digits and underscores"
            for path, name in named
            if isinstance(name, str) and not _TERRAFORM_NAME.fullmatch(name)]


def _item_problems(doc):
    problems = []
    try:
        validate(doc, "catalog-item")
    except SpecError as error:
        problems += error.problems
    if isinstance(doc.get("settings"), dict):
        problems += _settings_problems(doc["settings"])
    return problems + _name_problems(doc)


def _place_problems(doc, item, folder):
    """The file must say the same as the folder it is in."""
    expected = {"item": item, "tier": _TIER_FOLDERS[folder]}
    return [f"{field}: is {doc[field]}, but the folder says {value}"
            for field, value in expected.items() if field in doc and doc[field] != value]


# ---- reading a released item with git ----

def _git(clone, *args):
    """Run git in `clone` without prompting or using the network, and return what it prints."""
    # Variables such as GIT_DIR would point git at a different repository.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="", GIT_NO_REPLACE_OBJECTS="1")
    try:
        done = subprocess.run(["git", "-C", str(clone), *args], env=env,
                              stdin=subprocess.DEVNULL, capture_output=True)
    except OSError as error:
        raise SpecError([f"{clone}: git could not be run ({error.strerror})"]) from error
    if done.returncode:
        reason = done.stderr.decode("utf-8", "replace").strip().partition("\n")[0]
        raise SpecError([f"{clone}: git failed ({reason or 'no such tag or file'})"])
    return done.stdout


def load_item(clone: Path, source_url: str, item: str, version: str) -> CatalogItem:
    """Read `item` as it was tagged for `version`, never the working copy."""
    if not (isinstance(item, str) and ITEM_NAME.fullmatch(item)):
        raise SpecError([f"{item!r}: is not an item name such as aws/api-postgres"])
    if not (isinstance(version, str) and _VERSION.fullmatch(version)):
        raise SpecError([f"{item}: {version!r} is not a version such as 1.2.0"])
    label = f"{item}@{version}"
    cloud, name = item.split("/")
    tag = f"{item}/v{version}"
    ref = f"refs/tags/{tag}"
    files = [f"{cloud}/{folder}/{name}/item.yaml" for folder in _TIER_FOLDERS]
    try:
        try:
            _git(clone, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        except SpecError as error:
            raise SpecError([f"there is no usable tag {tag}; {error}"]) from error
        listed = _git(clone, "ls-tree", "-z", "--name-only", ref, "--", *files)
        found = [file for file in listed.decode("utf-8").split("\0") if file]
        if not found:
            raise SpecError([f"tag {tag} has no {cloud}/<tier>/{name}/item.yaml"])
        if len(found) > 1:
            raise SpecError([f"is in more than one tier folder: {', '.join(found)}"])
        try:
            text = _git(clone, "show", f"{ref}:{found[0]}").decode("utf-8")
        except UnicodeDecodeError as error:
            raise SpecError([f"{found[0]}: is not a UTF-8 text file"]) from error
        doc = parse_yaml(text)
        _, folder, _, _ = found[0].split("/")
        problems = _item_problems(doc) + _place_problems(doc, item, folder)
        if "version" in doc and doc["version"] != version:
            problems.append(f"version: is {doc['version']}, but the tag says {version}")
        if problems:
            raise SpecError(problems)
    except SpecError as error:
        raise SpecError([f"{label}: {problem}" for problem in error.problems]) from error
    return CatalogItem(
        item=item, tier=doc["tier"], version=version, path=found[0].removesuffix("/item.yaml"),
        fits=doc["fits"], source_url=source_url, needs_network=doc["needs_network"],
        outputs=tuple(doc["outputs"]), settings=doc["settings"],
        locked={}, notes=tuple(doc.get("notes", ())))


# ---- the company's approved items ----

def _lock_problems(where, item, locked):
    """A locked value must be for a declared setting and be one that setting accepts."""
    properties = item.settings.get("properties", {})
    problems = []
    for name, value in locked.items():
        if name not in properties:
            problems.append(f"{where}.{name}: is not a setting of {item.item}")
            continue
        problems += value_problems(value, properties[name], [f"{where}.{name}"])
    return problems


def approved_items(company: dict, clones: dict[str, Path]) -> dict[str, CatalogItem]:
    """Every approved item, keyed by item name, with the company's locks attached."""
    urls = {source["name"]: source["url"] for source in company["catalog"]["sources"]}
    items, problems = {}, []
    for name, approval in company["catalog"]["approved"].items():
        where = f"catalog.approved.{name}"
        source = approval["source"]
        if source not in clones:
            problems.append(f"{where}.source: no local clone given for source {source}")
            continue
        try:
            item = load_item(clones[source], urls[source], name, approval["version"])
        except SpecError as error:
            problems += [f"{where}: {problem}" for problem in error.problems]
            continue
        locked = copy.deepcopy(approval.get("locked", {}))
        problems += _lock_problems(f"{where}.locked", item, locked)
        items[name] = replace(item, locked=locked)
    if problems:
        raise SpecError(problems)
    return items


# ---- checking a catalog's own files ----

def check_catalog(root: Path) -> None:
    """Check every item of the catalog at `root` as its files stand now."""
    root = Path(root)
    problems, tiers, versions, used = [], {}, {}, []
    files = sorted(root.rglob("item.yaml"))
    if not files:
        raise SpecError([f"{root}: there are no catalog items here"])
    for file in files:
        where = file.relative_to(root).as_posix()
        parts = where.split("/")
        if len(parts) != 4 or parts[0] not in CLOUDS or parts[1] not in _TIER_FOLDERS:
            problems.append(f"{where}: must be at <{'|'.join(CLOUDS)}>/"
                            f"<{'|'.join(_TIER_FOLDERS)}>/<name>/item.yaml")
            continue
        cloud, folder, name, _ = parts
        item, tier = f"{cloud}/{name}", _TIER_FOLDERS[folder]
        if item in tiers:
            problems.append(f"{where}: {item} is in more than one tier folder")
        tiers.setdefault(item, tier)
        try:
            doc = load_yaml(file)
        except SpecError as error:
            problems += [f"{where}: {problem.removeprefix(f'{file}: ')}"
                         for problem in error.problems]
            continue
        versions[item] = doc.get("version")
        found = _item_problems(doc)
        problems += [f"{where}: {problem}"
                     for problem in found + _place_problems(doc, item, folder)]
        if isinstance(doc.get("uses"), list):
            entries = [entry for entry in doc["uses"] if isinstance(entry, str)]
            used.append((where, cloud, tier, entries))
    # Checked last, once every item's tier and version are known. An item calls the ones it uses
    # by relative path, so it gets the copy at its own tag: `uses` must name that copy's version.
    for where, cloud, tier, uses in used:
        for entry in uses:
            other, _, version = entry.partition("@")
            if other.partition("/")[0] != cloud:
                problems.append(f"{where}: uses: {other} is for another cloud; "
                                f"only {cloud} items can be used")
            elif other not in tiers:
                problems.append(f"{where}: uses: {other} is not in this catalog")
            elif _TIERS.index(tiers[other]) >= _TIERS.index(tier):
                problems.append(f"{where}: uses: a {tier} can only use lower tiers, "
                                f"but {other} is a {tiers[other]}")
            elif isinstance(versions.get(other), str) and version != versions[other]:
                problems.append(f"{where}: uses: {entry} does not match the copy in this "
                                f"catalog, which is {versions[other]}")
    if problems:
        raise SpecError(problems)
