"""R04 phase A: pure, offline publication lifecycle for one segment.

States belong to a caller-selected session and segment. Only that caller can
advance the connection epoch; packets cannot open a session or an epoch.
"""

from dataclasses import dataclass, replace
from typing import Literal


Kind = Literal["provisional", "committed", "final", "cancelled"]
Terminal = Literal["final", "cancelled"]


@dataclass(frozen=True)
class Event:
    session: str
    segment: str
    epoch: int
    revision: int
    kind: Kind
    text: bytes = b""
    committed_bytes: int = 0


@dataclass(frozen=True)
class Publication:
    session: str
    segment: str
    epoch: int
    last: Event | None = None
    committed: bytes = b""
    preview: bytes = b""
    terminal: Terminal | None = None


@dataclass(frozen=True)
class Decision:
    state: Publication
    status: Literal["accepted", "duplicate", "stale", "wrong_scope", "terminal", "invalid"]
    # Only the first accepted final is eligible for a final-only consumer.
    publish_final: bytes | None = None


def advance_epoch(state: Publication, epoch: int) -> Publication:
    """Fence old traffic; revisions restart, but terminal/committed data survives."""
    if type(epoch) is not int or epoch <= state.epoch:
        raise ValueError("new epoch must be strictly greater")
    return replace(
        state, epoch=epoch, last=None,
        preview=state.preview if state.terminal else state.committed,
    )


def reduce_publication(state: Publication, event: Event) -> Decision:
    """Apply a complete UTF-8 snapshot. Rejections return the original object.

    Only committed events grow the prefix before final; provisional snapshots
    may revise the suffix. The first accepted terminal wins. Cancellation
    withdraws the uncommitted suffix but never retracts the committed bytes.
    """
    if (
        type(event.epoch) is not int or event.epoch < 0
        or type(event.revision) is not int or event.revision < 0
    ):
        return Decision(state, "invalid")
    if (event.session, event.segment, event.epoch) != (state.session, state.segment, state.epoch):
        return Decision(state, "wrong_scope")
    if state.last is not None and event.revision <= state.last.revision:
        if event.revision == state.last.revision:
            return Decision(state, "duplicate" if event == state.last else "invalid")
        return Decision(state, "stale")
    if state.terminal is not None:
        return Decision(state, "terminal")
    if (
        event.kind not in ("provisional", "committed", "final", "cancelled")
        or type(event.text) is not bytes
        or type(event.committed_bytes) is not int
        or not 0 <= event.committed_bytes <= len(event.text)
    ):
        return Decision(state, "invalid")
    if event.kind == "cancelled":
        if event.text or event.committed_bytes:
            return Decision(state, "invalid")
        return Decision(
            replace(state, last=event, preview=state.committed, terminal="cancelled"),
            "accepted",
        )
    # A final implicitly commits the entire snapshot; its explicit length can
    # be omitted (0) for the legacy whole-segment wrapper.
    if event.kind == "final" and event.committed_bytes not in (0, len(event.text)):
        return Decision(state, "invalid")
    n = len(event.text) if event.kind == "final" else event.committed_bytes
    try:
        event.text.decode("utf-8")
        prefix = event.text[:n]
        prefix.decode("utf-8")
    except UnicodeDecodeError:
        return Decision(state, "invalid")
    if not prefix.startswith(state.committed):
        return Decision(state, "invalid")
    if event.kind == "provisional" and prefix != state.committed:
        return Decision(state, "invalid")
    final = event.kind == "final"
    return Decision(
        replace(state, last=event, committed=prefix, preview=event.text,
                terminal="final" if final else None),
        "accepted",
        publish_final=event.text if final else None,
    )
