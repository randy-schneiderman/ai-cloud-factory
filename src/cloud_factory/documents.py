"""Safe YAML in and out."""
import math
from pathlib import Path

import yaml

from .errors import SpecError

_TIMESTAMP = "tag:yaml.org,2002:timestamp"
_MERGE = "tag:yaml.org,2002:merge"
_TEXT = "tag:yaml.org,2002:str"
_FLOAT = "tag:yaml.org,2002:float"


class _Loader(yaml.SafeLoader):
    """SafeLoader that leaves dates as the text that was written."""


_Loader.yaml_implicit_resolvers = {
    first: [(tag, pattern) for tag, pattern in resolvers if tag != _TIMESTAMP]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Loader.add_constructor(_TIMESTAMP, yaml.SafeLoader.construct_yaml_str)


class _Dumper(yaml.SafeDumper):
    """SafeDumper that writes repeated values out in full, never as ``&id001``."""

    def ignore_aliases(self, data):
        return True


def _is_unbounded(node):
    """Whether a number is .nan or infinite. No limit in a schema holds against those."""
    if node.tag != _FLOAT:
        return False
    try:
        return not math.isfinite(yaml.constructor.SafeConstructor().construct_yaml_float(node))
    except ValueError:
        return False  # not a number at all; reading the document reports it


def _node_problems(node, path, open_nodes, checked):
    """Find repeated or non-text keys, unusable numbers, and values that contain themselves."""
    if id(node) in open_nodes:
        return [f"{path}: refers back to itself"]
    if isinstance(node, yaml.ScalarNode):
        if _is_unbounded(node):
            return [f"{path}: must be an ordinary number, not .nan or .inf"]
        return []
    if id(node) in checked:
        return []
    open_nodes.add(id(node))
    problems = []
    if isinstance(node, yaml.SequenceNode):
        for index, child in enumerate(node.value):
            problems += _node_problems(child, f"{path}[{index}]", open_nodes, checked)
    else:
        seen = set()
        for key, value in node.value:
            name = key.value if isinstance(key, yaml.ScalarNode) else "?"
            where = f"{path}.{name}" if path else name
            if key.tag == _MERGE:
                pass
            elif key.tag != _TEXT:
                problems.append(f"{where}: this name is not read as text; put it in quotes")
            elif name in seen:
                problems.append(f"{where}: appears twice")
            else:
                seen.add(name)
            problems += _node_problems(value, where, open_nodes, checked)
    open_nodes.discard(id(node))
    checked.add(id(node))
    return problems


def parse_yaml(text: str) -> dict:
    """Read one YAML document whose top level is a map."""
    try:
        loader = _Loader(text)
        try:
            node = loader.get_single_node()
            if not isinstance(node, yaml.MappingNode):
                raise SpecError(["spec: must be a set of `name: value` lines"])
            problems = _node_problems(node, "", set(), set())
            if problems:
                raise SpecError(problems)
            return loader.construct_document(node)
        finally:
            loader.dispose()
    except SpecError:
        raise
    except yaml.MarkedYAMLError as error:
        mark = error.problem_mark or error.context_mark
        where = f"line {mark.line + 1}, column {mark.column + 1}" if mark else "spec"
        raise SpecError([f"{where}: not valid YAML ({error.problem})"]) from error
    except Exception as error:
        # PyYAML also raises ValueError, KeyError, RecursionError and others on bad input.
        raise SpecError([f"spec: not valid YAML ({type(error).__name__}: {error})"]) from error


def read_text(path: Path) -> str:
    """Read a text file. Problems start with the file's name."""
    try:
        return Path(path).read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise SpecError([f"{path}: is not a UTF-8 text file"]) from error
    except OSError as error:
        raise SpecError([f"{path}: cannot be read ({error.strerror})"]) from error


def load_yaml(path: Path) -> dict:
    """Read a YAML file. Problems start with the file's name."""
    text = read_text(path)
    try:
        return parse_yaml(text)
    except SpecError as error:
        raise SpecError([f"{path}: {problem}" for problem in error.problems]) from error


def dump_yaml(doc: dict) -> str:
    """Write a document as YAML, keeping key order."""
    return yaml.dump(doc, Dumper=_Dumper, sort_keys=False, default_flow_style=False,
                     allow_unicode=True)


def flow_yaml(value: dict) -> str:
    """Write a map as YAML on one line, such as ``{a: 1}``, for a person to approve.

    Characters outside ASCII are escaped: some are invisible or change the order of the text.
    """
    return yaml.dump(value, Dumper=_Dumper, sort_keys=False, default_flow_style=True,
                     allow_unicode=False, width=math.inf).rstrip("\n")
