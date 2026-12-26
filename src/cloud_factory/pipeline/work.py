"""Which boundaries need a run."""
import hashlib
import json
import sys
from dataclasses import asdict
from datetime import date

from .. import __version__
from ..boundaries import Boundary
from ..company import guardrails_for
from .records import Records

LIMIT = 250  # GitHub starts at most 256 jobs from one matrix


def fingerprint(company: dict, boundary: Boundary, approved: dict, today: date) -> str:
    """The hash of everything a boundary is built from.

    Exceptions count only through the guardrails they give this boundary today, so that one
    for another boundary, or a change of date that expires nothing, changes nothing.
    """
    made_from = {
        "company": {key: value for key, value in company.items() if key != "exceptions"},
        "guardrails": guardrails_for(company, boundary.id, today),
        "boundary": asdict(boundary),
        "approved": {name: asdict(item) for name, item in approved.items()},
        "factory": __version__,
    }
    text = json.dumps(made_from, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _failed(records, boundary_id, applied):
    """Whether a root was tried after the last success and did not succeed."""
    root = records.attempt(boundary_id)
    return (root is not None
            and hashlib.sha256(root.encode("utf-8")).hexdigest() != applied["attempt"])


def due(company: dict, boundaries: list[Boundary], approved: dict, records: Records,
        today: date, *, everything: bool) -> list[Boundary]:
    """The boundaries to run, the longest unapplied first, at most LIMIT.

    One is due if it is new or changed, failed last time or its handoff was not delivered.
    With `everything`, all are.
    """
    found = []
    for boundary in boundaries:
        applied = records.applied(boundary.id)
        if (everything or applied is None or not applied["delivered"]
                or applied["fingerprint"] != fingerprint(company, boundary, approved, today)
                or _failed(records, boundary.id, applied)):
            # Never applied sorts before every time.
            found.append(("" if applied is None else applied["at"], boundary.id, boundary))
    found.sort(key=lambda entry: entry[:2])
    waiting = len(found) - LIMIT
    if waiting > 0:
        more = "boundary is due and waits" if waiting == 1 else "boundaries are due and wait"
        print(f"note: {waiting} more {more}; one run takes at most {LIMIT}", file=sys.stderr)
    return [boundary for _, _, boundary in found[:LIMIT]]
