"""Reading what the commands work from: specs, Terraform's outputs, and catalogs.

A problem starts with the file, or the root, that it is about.
"""
import json
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from .catalog import approved_items
from .company import effective_company
from .documents import load_yaml, read_text
from .errors import SpecError


@contextmanager
def about(path):
    """Put the file's name in front of the problems found in what it says."""
    try:
        yield
    except SpecError as error:
        raise SpecError([f"{path}: {problem}" for problem in error.problems]) from error


def gather(*steps):
    """The result of every step, or SpecError with the problems of all that failed."""
    results, problems = [], []
    for step in steps:
        try:
            results.append(step())
        except SpecError as error:
            problems += error.problems
    if problems:
        raise SpecError(problems)
    return results


def file_beside(spec_path, name, where):
    """The file that the spec at `spec_path` calls `name`, never one outside the spec's folder.

    `where` is the setting that names it.
    """
    try:
        folder = Path(spec_path).parent.resolve()
        target = (folder / name).resolve()
        inside = not Path(name).is_absolute() and target.is_relative_to(folder)
        is_file = target.is_file()
    except (OSError, ValueError, RuntimeError) as error:
        raise SpecError([f"{where}: {name} cannot be read"]) from error
    if not inside:
        raise SpecError([f"{where}: {name} must be a relative path that stays in the folder "
                         f"of {spec_path}"])
    if not is_file:
        # Also keeps out devices and pipes, which may never end.
        raise SpecError([f"{where}: {name} is not a file that can be read"])
    return target


def _not_json(constant):
    raise ValueError(f"{constant} is not JSON")


def _once(path, pairs):
    """A JSON object's members, refusing a name that appears twice: the last would win."""
    members = {}
    for name, value in pairs:
        if name in members:
            raise SpecError([f"{path}: {name}: appears twice"])
        members[name] = value
    return members


_ADVICE = "give the file that `terraform output -json` prints"


def terraform_outputs(path):
    """The values in a file holding what `terraform output -json` prints."""
    try:
        doc = json.loads(read_text(path), parse_constant=_not_json,
                         object_pairs_hook=partial(_once, path))
    except (ValueError, RecursionError) as error:
        raise SpecError([f"{path}: is not valid JSON; {_ADVICE}"]) from error
    return output_values(doc, path)


def output_values(doc, where):
    """The values in what `terraform output -json` prints. `where` is the file or root it is of.

    Problems name outputs and never show a value, which could be a secret.
    """
    if not isinstance(doc, dict):
        raise SpecError([f"{where}: does not hold outputs by name; {_ADVICE}"])
    values, problems = {}, []
    for name, output in doc.items():
        if not (isinstance(output, dict) and "value" in output
                and isinstance(output.get("sensitive"), bool)):
            problems.append(f"{where}: {name}: is not an output with `value` and `sensitive`; "
                            f"{_ADVICE}")
        elif output["sensitive"]:
            problems.append(f"{where}: {name}: is marked sensitive, and the factory takes no "
                            "secrets")
        else:
            values[name] = output["value"]
    if problems:
        raise SpecError(problems)
    return values


def place_ids_at(path):
    """The `place_ids` in a file holding the foundation root's outputs."""
    return place_ids(terraform_outputs(path), path)


def place_ids(values, where):
    """The `place_ids` output of the foundation root."""
    places = values.get("place_ids")
    if places is None:
        raise SpecError([f"{where}: place_ids: is required but missing"])
    if not (isinstance(places, dict)
            and all(isinstance(value, str) for value in places.values())):
        raise SpecError([f"{where}: place_ids: must be a map of each place to its ID"])
    return places


def company_at(path):
    """The effective settings of the company spec at `path`."""
    doc = load_yaml(path)
    with about(path):
        return effective_company(doc)


def read_catalog(company, clones):
    """The company's approved items, read from the clones given with --catalog."""
    sources = [source["name"] for source in company["catalog"]["sources"]]
    problems = [f"--catalog {name}: is not one of catalog.sources in the company spec"
                for name in clones if name not in sources]
    try:
        approved = approved_items(company, clones)
    except SpecError as error:
        raise SpecError(problems + error.problems) from error
    if problems:
        raise SpecError(problems)
    return approved


def foundation_parts(spec, company, clones):
    """What the foundation root is made of besides the company's settings: the approved items, and
    the text of each policy by its name."""
    def document(index, policy):
        where = f"{spec}: policies[{index}].file"
        return read_text(file_beside(spec, policy["file"], where))

    approved, *texts = gather(
        lambda: read_catalog(company, clones),
        *[partial(document, index, policy) for index, policy in enumerate(company["policies"])])
    return approved, {policy["name"]: text for policy, text in zip(company["policies"], texts)}
