"""Read what a cloud organization already has, and suggest answers to the interview.

Each cloud has a module of its own here, `azure`, `aws` or `gcp`, with two names:

- `READ_ONLY`: the commands it may run, each as the whole words the command starts with, such as
  `("aws", "organizations", "list-roots")`. List only commands that change nothing.
- `facts(run) -> Detection`: `run` takes such a command with its arguments, as a list, and
  returns the JSON it prints, so ask the CLI for JSON.

A module is found by its name, so adding one changes no other file.
"""
import importlib
import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

from ..errors import SpecError

Run = Callable[[list[str]], object]

TIMEOUT = 60  # seconds for one command

_CLIS = {"az": "the Azure CLI", "aws": "the AWS CLI", "gcloud": "the Google Cloud CLI"}
_SIGN_IN = {"az": "az login", "aws": "aws sso login", "gcloud": "gcloud auth login"}

# Options that make a reading command talk to another place or as someone else, take its input
# from a file, or print credentials.
_REFUSED_OPTIONS = ("--endpoint-url", "--no-verify-ssl", "--ca-bundle", "--cli-input-json",
                    "--cli-input-yaml", "--flags-file", "--impersonate-service-account",
                    "--access-token-file", "--debug", "--log-http")
# The CLIs replace such a value with what the file or address holds.
_REFUSED_VALUES = ("@", "file://", "fileb://", "http://", "https://")


@dataclass(frozen=True)
class Detection:
    starting_point: str
    answers: dict  # by question ID
    findings: list[str]
    by_hand: list[str]  # steps a person has to do


def _module(cloud):
    name = f"{__name__}.{cloud}"
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as error:
        if error.name != name:
            raise  # the detector is there and lacks something else
        raise SpecError([f"detect does not support {cloud} yet"]) from error


def detect(cloud: str, run: Run) -> Detection:
    return _module(cloud).facts(run)


def _changes_the_command(argument):
    option, _, value = argument.partition("=")
    if not argument.startswith("-"):
        value = argument
    # The CLIs also take an option cut short, such as --endpoint.
    cut_short = len(option) > 2 and option.startswith("--") and any(
        refused.startswith(option) for refused in _REFUSED_OPTIONS)
    return cut_short or value.startswith(_REFUSED_VALUES)


def _is_read_only(argv, read_only):
    for prefix in read_only:
        if prefix and tuple(argv[:len(prefix)]) == tuple(prefix):
            return not any(_changes_the_command(word) for word in argv[len(prefix):])
    return False


def runner(cloud: str) -> Run:
    """The `run` of one cloud's detector, which starts only what its `READ_ONLY` allows."""
    read_only = _module(cloud).READ_ONLY

    def run(argv):
        command = " ".join(argv)

        def refuse(message):
            return SpecError([f"{command}: {message}"])

        if not _is_read_only(argv, read_only):
            raise refuse("is not a read-only command that detect may run")
        program = argv[0]
        try:
            # No shell, and nothing to read: a CLI that asks a question gets no yes.
            done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                                  timeout=TIMEOUT)
        except FileNotFoundError as error:
            raise refuse(f"`{program}` is not installed; install "
                         f"{_CLIS.get(program, program)}") from error
        except subprocess.TimeoutExpired as error:
            raise refuse(f"took more than {TIMEOUT} seconds") from error
        except (OSError, ValueError) as error:
            raise refuse(f"cannot be run ({error})") from error
        if done.returncode:
            said = " ".join(done.stderr.decode("utf-8", "replace").split())[:500]
            raise refuse(f"failed ({said or f'exit status {done.returncode}'}); check that you "
                         f"are signed in (`{_SIGN_IN.get(program, program)}`) and may read this")
        try:
            return json.loads(done.stdout)
        except (ValueError, RecursionError) as error:
            raise refuse("did not print JSON") from error

    return run
