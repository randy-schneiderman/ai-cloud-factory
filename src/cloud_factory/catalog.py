"""Read catalog items from a company's clones and check a catalog."""
import copy
import os
import re
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path

from jsonschema import Draft202012Validator

from .documents import load_yaml, parse_yaml
from .errors import SpecError
from .schemas import validate

_CLOUDS = ("azure", "aws", "gcp")
# Folder -> tier, lowest tier first. An item may only use items of an earlier tier.
_TIER_FOLDERS = {"modules": "module", "solutions": "solution", "blueprints": "blueprint"}
_TIERS = list(_TIER_FOLDERS.values())
# Terraform already gives these a meaning inside a module block, or the factory fills them in.
_RESERVED_SETTINGS = ("source", "version", "providers", "count", "for_each", "depends_on",
                      "context")
# Matched in full, so neither can be read by git as an option or lead out of the item's folder.
_ITEM = re.compile(r"(azure|aws|gcp)/[a-z]([a-z0-9-]*[a-z0-9])?")
_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
# Settings are copied into the handoff file, so they cannot point anywhere, even at themselves.
_REFERENCE_KEYWORDS = ("$ref", "$dynamicRef", "$recursiveRef", "$defs", "$id", "$anchor",
                       "$dynamicAnchor", "$recursiveAnchor")
# All that the top level of `settings` may hold. A condition between settings would stop being
# enforced as soon as one of them took another item's output.
_TOP_KEYWORDS = ("type", "properties", "required", "additionalProperties", "title",
                 "description")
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
    uses: tuple[str, ...]
    outputs: tuple[str, ...]
    settings: dict
    locked: dict


# ---- rules for one item.yaml, shared by load_item and check_catalog ----

def _has_inner_anchor(pattern):
    """Whether an unescaped `$` outside a character class comes before the end.

    Only a final `$` is checked strictly; elsewhere Python lets a newline follow it.
    """
    index, in_class = 0, False
    while index < len(pattern):
        char = pattern[index]
        if char == "\\":
            index += 1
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
        elif char == "$" and index != len(pattern) - 1:
            return True
        index += 1
    return False


def _keyword_problems(schema, path):
    """Find rules that would not be fully enforced, in this schema and the ones inside it.

    Only schemas are searched, not setting names or values.
    """
    if not isinstance(schema, dict):
        return []
    problems = [f"{path}.{key}: is not allowed; write the setting out in full"
                for key in schema if key in _REFERENCE_KEYWORDS]
    if "$schema" in schema:  # switches the checker back to its unadjusted rules
        problems.append(f"{path}.$schema: is not allowed; remove it")
    if "patternProperties" in schema:
        problems.append(f"{path}.patternProperties: is not allowed; "
                        "name each setting under properties")
    if "format" in schema and schema["format"] != "date":
        problems.append(f"{path}.format: only date is checked; use pattern instead")
    pattern = schema.get("pattern")
    if isinstance(pattern, str) and _has_inner_anchor(pattern):
        problems.append(f"{path}.pattern: `$` may only be the last character; "
                        "group the choices, as in ^(a|b)$")
    children = [(f"{path}.{key}", schema[key]) for key in _ONE_SCHEMA if key in schema]
    for key in _LIST_OF_SCHEMAS:
        if isinstance(schema.get(key), list):
            children += [(f"{path}.{key}[{index}]", child)
                         for index, child in enumerate(schema[key])]
    for key in _MAP_OF_SCHEMAS:
        if isinstance(schema.get(key), dict):
            children += [(f"{path}.{key}.{name}", child) for name, child in schema[key].items()]
    return problems + [problem for where, child in children
                       for problem in _keyword_problems(child, where)]


def _settings_problems(settings):
    """Unknown settings must be an error, no setting may take a reserved name, and every
    rule must be one that is enforced."""
    problems = []
    if settings.get("type") != "object":
        problems.append("settings.type: must be object")
    if settings.get("additionalProperties") is not False:
        problems.append("settings.additionalProperties: must be false, "
                        "so that unknown settings are rejected")
    # These are reported below, at any depth.
    elsewhere = (*_REFERENCE_KEYWORDS, "$schema", "patternProperties")
    problems += [f"settings.{key}: is not allowed here; put rules inside one setting's own schema"
                 for key in settings if key not in _TOP_KEYWORDS and key not in elsewhere]
    properties = settings.get("properties")
    if isinstance(properties, dict):
        problems += [f"settings.properties.{name}: {name} is a reserved name; rename the setting"
                     for name in properties if name in _RESERVED_SETTINGS]
    return problems + _keyword_problems(settings, "settings")


def _item_problems(doc):
    problems = []
    try:
        validate(doc, "catalog-item")
    except SpecError as error:
        problems += error.problems
    if isinstance(doc.get("settings"), dict):
        problems += _settings_problems(doc["settings"])
    return problems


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
    if not (isinstance(item, str) and _ITEM.fullmatch(item)):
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
        uses=tuple(doc["uses"]), outputs=tuple(doc["outputs"]), settings=doc["settings"],
        locked={})


# ---- the company's approved items ----

def _lock_problems(where, item, locked):
    """A locked value must be for a declared setting and be one that setting accepts."""
    properties = item.settings.get("properties", {})
    problems = []
    for name, value in locked.items():
        if name not in properties:
            problems.append(f"{where}.{name}: is not a setting of {item.item}")
            continue
        problems += [f"{where}.{name}: {error.message}"
                     for error in Draft202012Validator(properties[name]).iter_errors(value)]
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
    problems, tiers, used = [], {}, []
    files = sorted(root.rglob("item.yaml"))
    if not files:
        raise SpecError([f"{root}: there are no catalog items here"])
    for file in files:
        where = file.relative_to(root).as_posix()
        parts = where.split("/")
        if len(parts) != 4 or parts[0] not in _CLOUDS or parts[1] not in _TIER_FOLDERS:
            problems.append(f"{where}: must be at <{'|'.join(_CLOUDS)}>/"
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
        found = _item_problems(doc)
        problems += [f"{where}: {problem}"
                     for problem in found + _place_problems(doc, item, folder)]
        if isinstance(doc.get("uses"), list):
            entries = [entry for entry in doc["uses"] if isinstance(entry, str)]
            used.append((where, cloud, tier, entries))
    # Checked last, once every item's tier is known. The version after `@` may differ from the
    # one on disk, because items are released separately.
    for where, cloud, tier, uses in used:
        for entry in uses:
            other = entry.partition("@")[0]
            if other.partition("/")[0] != cloud:
                problems.append(f"{where}: uses: {other} is for another cloud; "
                                f"only {cloud} items can be used")
            elif other not in tiers:
                problems.append(f"{where}: uses: {other} is not in this catalog")
            elif _TIERS.index(tiers[other]) >= _TIERS.index(tier):
                problems.append(f"{where}: uses: a {tier} can only use lower tiers, "
                                f"but {other} is a {tiers[other]}")
    if problems:
        raise SpecError(problems)
