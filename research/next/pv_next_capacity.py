"""Offline F06: partition a parent PCM extent without losing samples."""

from bisect import bisect_right
from dataclasses import dataclass
from typing import Iterable, Literal


@dataclass(frozen=True)
class Span:
    """Half-open [start, end) offsets into the original parent PCM buffer."""

    start: int
    end: int


class UnsafeCutError(ValueError):
    """No safe boundary will fit at the current position."""


def _int(name: str, value: int, minimum: int) -> None:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")


def plan_spans(
    parent_pcm_samples: int,
    *,
    pcm_cap_samples: int,
    context_pcm_cap_samples: int,
    safe_cuts: Iterable[int] = (),
    fallback: Literal["hard_split", "reject"] = "hard_split",
    pre_roll_samples: int = 0,
    post_roll_samples: int = 0,
    padding_samples: int = 0,
) -> tuple[Span, ...]:
    """Plan contiguous spans bounded by both capacities.

    Parent length already includes pre-roll, post-roll and padding; the
    optional counts describe components of that length, not extra samples.
    Both caps must be expressed as total PCM samples, in the same sample
    domain as the parent. The caller must establish any context-token to
    PCM conversion, reserving prompt and generation budget before calling.
    Safe cuts are interior absolute parent offsets. Pick the farthest
    reachable safe cut whenever another child is needed; otherwise hard-cut
    at capacity or raise with no partial result. Never add padding per child.
    The empty parent has an empty plan.
    """
    _int("parent_pcm_samples", parent_pcm_samples, 0)
    _int("pcm_cap_samples", pcm_cap_samples, 1)
    _int("context_pcm_cap_samples", context_pcm_cap_samples, 1)
    _int("pre_roll_samples", pre_roll_samples, 0)
    _int("post_roll_samples", post_roll_samples, 0)
    _int("padding_samples", padding_samples, 0)
    if pre_roll_samples + post_roll_samples + padding_samples > parent_pcm_samples:
        raise ValueError("pre-roll, post-roll and padding exceed parent PCM length")
    if fallback not in ("hard_split", "reject"):
        raise ValueError("fallback must be hard_split or reject")
    cuts = set()
    for cut in safe_cuts:
        _int("safe_cut", cut, 1)
        if cut >= parent_pcm_samples:
            raise ValueError("safe cuts must be interior parent offsets")
        cuts.add(cut)
    ordered = sorted(cuts)
    cap = min(pcm_cap_samples, context_pcm_cap_samples)
    spans = []
    start = 0
    while start < parent_pcm_samples:
        end = min(start + cap, parent_pcm_samples)
        if end < parent_pcm_samples:
            i = bisect_right(ordered, end) - 1
            if i >= 0 and ordered[i] > start:
                end = ordered[i]
            elif fallback == "reject":
                raise UnsafeCutError(
                    f"no safe cut in ({start}, {end}] for parent of {parent_pcm_samples} samples"
                )
        spans.append(Span(start, end))
        start = end
    return tuple(spans)
