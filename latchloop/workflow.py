"""Policy and finite-state machine. No I/O or implicit tool calls here."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json

from transitions import Machine, MachineError


class Invalid(ValueError):
    """A request is malformed."""


class Conflict(RuntimeError):
    """The state no longer allows the requested action."""


class Busy(Conflict):
    """A lease or retry timer is still active."""


class Fenced(Conflict):
    """A stale worker cannot acknowledge another worker's delivery."""


class NotFound(LookupError):
    pass


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def fingerprint(value: object) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


STATES = ("new", "review", "ready", "delivering", "done", "rejected")
EDGES = (
    ("draft", "new", "review"),
    ("revise", "review", "review"),
    ("approve", "review", "ready"),
    ("reject", "review", "rejected"),
    ("claim", "ready", "delivering"),
    ("reclaim", "delivering", "delivering"),
    ("defer", "delivering", "ready"),
    ("ack", "delivering", "done"),
)


def machine(initial: str = "new") -> Machine:
    # A fresh transitions model is loaded from the persisted state per command.
    # Only these events exist: no implicit to_done(), no invalid-trigger fallback.
    return Machine(states=list(STATES), initial=initial, transitions=[list(t) for t in EDGES],
                   auto_transitions=False, ignore_invalid_triggers=False)


def transition(model: Machine, event: str) -> str:
    if event not in model.events:
        raise Conflict(f"Unknown workflow event: {event}")
    try:
        model.trigger(event)
    except MachineError as error:
        raise Conflict(f"Cannot {event} a run in {model.state}") from error
    return model.state


@dataclass(frozen=True)
class Change:
    title: str
    detail: str
    audience: str = "public"


# Deliberately synthetic. Internal entries test filtering; no client input becomes a tool target.
SCENARIOS = {
    "atlas": ("Atlas 2.4", (
        Change("Faster document previews", "Previously viewed pages open from a local cache."),
        Change("Keyboard navigation", "Use the arrow keys to switch between previews."),
        Change("Internal build rotation", "Replace a synthetic test fixture.", "internal"),
    )),
    "brook": ("Brook 1.8", (
        Change("Resumable imports", "Interrupted jobs pick up at the last completed batch."),
        Change("Duplicate detection", "A repeated batch is marked as already imported."),
        Change("Internal rehearsal", "Rotate sample job names.", "internal"),
    )),
    "orbit": ("Orbit 3.1", (
        Change("Smaller exports", "Choose a date range before generating a report."),
        Change("Accessible charts", "Every chart now includes a text summary."),
        Change("Internal migration", "Switch the demo table name.", "internal"),
    )),
}


def draft(scenario: str, revision: int) -> dict:
    """A replaceable, deterministic planner: observe -> filter -> propose one tool call."""
    if not isinstance(scenario, str) or scenario not in SCENARIOS:
        raise Invalid("Choose a listed synthetic scenario.")
    release, changes = SCENARIOS[scenario]
    detailed = revision % 2 == 0
    items = [f"{c.title}. {c.detail}" if detailed else c.title for c in changes if c.audience == "public"]
    return {"tool": "publish_note", "release": release, "items": items,
            "format": "detailed" if detailed else "brief"}


def effect_key(run_id: str, revision: int, digest: str) -> str:
    # Attempts, worker names and delivery leases must never enter this key.
    return fingerprint(["publish_note", run_id, revision, digest])
