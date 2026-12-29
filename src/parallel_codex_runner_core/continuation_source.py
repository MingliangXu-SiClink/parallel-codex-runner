"""Single authoritative continuation-source selection.

``pcrd`` run summaries and the daemon-owned follow-up queue both decide which
completed Agent result a follow-up continues from. They must make the exact
same decision, so both delegate to this pure, UI-free module.

Selection order:

1. ``finalized``   - the adopted result, when it may still be continued.
2. ``manual``      - an explicit user choice. A manual choice may select a
                     rejected or stale result because the user asked for it.
3. ``selected``    - a previous automatic choice that is still eligible.
4. ``recommended`` - the best result by ``recommend_by`` (``select_best_fn``),
                     then the reported recommendation.
5. ``eligible``    - the first remaining automatic candidate.

Automatic steps (3-5) never choose rejected or stale results.
"""

from __future__ import annotations

from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

DEFAULT_RECOMMEND_BY = "model"
RECOMMENDATION_MODES = frozenset({DEFAULT_RECOMMEND_BY, "duration", "reasoning_tokens"})

SelectBestFn = Callable[[Sequence[int], str], Optional[int]]

__all__ = [
    "DEFAULT_RECOMMEND_BY",
    "RECOMMENDATION_MODES",
    "agent_can_continue",
    "eligible_continuation_agents",
    "select_continuation_source",
]


def _agent_id(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def agent_can_continue(raw: Mapping[str, Any]) -> bool:
    """Return whether one Agent summary grants continuation rights.

    ``can_continue`` is authoritative when present. Older summaries derive it
    from a successful status with an available, acceptable workspace.
    """

    can_continue = raw.get("can_continue")
    if can_continue is None:
        status = _text(raw.get("status")).lower()
        can_continue = (
            status == "success"
            and raw.get("workspace_available") is not False
            and raw.get("can_accept") is not False
        )
    return bool(can_continue)


def _is_automatic_candidate(raw: Mapping[str, Any]) -> bool:
    return not raw.get("rejected") and not raw.get("stale")


def eligible_continuation_agents(
    agents: Iterable[Any],
    *,
    allow_rejected_or_stale: bool = False,
) -> list[int]:
    """Return continuable Agent ids in summary order, without duplicates.

    Rejected and stale results are excluded unless explicitly allowed (only
    a finalized or manually selected source may use them).
    """

    result: list[int] = []
    for raw in agents or ():
        if not isinstance(raw, Mapping):
            continue
        agent = _agent_id(raw.get("agent"))
        if agent is None or agent in result:
            continue
        if not agent_can_continue(raw):
            continue
        if not allow_rejected_or_stale and not _is_automatic_candidate(raw):
            continue
        result.append(agent)
    return result


def _normalized_recommend_by(value: Any) -> str:
    text = _text(value)
    return text or DEFAULT_RECOMMEND_BY


def select_continuation_source(
    *,
    finalized_agent: Any,
    selected_agent: Any,
    manual_selected_agent: Any,
    recommended_agent: Any,
    agents: Iterable[Any],
    recommend_by: Any = None,
    select_best_fn: SelectBestFn | None = None,
) -> dict[str, Any]:
    """Choose the Agent a follow-up continues from.

    Returns ``{"agent", "reason", "eligible_agents", "recommend_by"}`` where
    ``eligible_agents`` lists every Agent that may currently be continued
    (including rejected or stale results, which only finalized/manual
    selection may use).
    """

    agents = list(agents or ())
    by = _normalized_recommend_by(recommend_by)
    eligible = eligible_continuation_agents(agents, allow_rejected_or_stale=True)
    automatic = eligible_continuation_agents(agents)

    def result(agent: int | None, reason: str) -> dict[str, Any]:
        return {
            "agent": agent,
            "reason": reason,
            "eligible_agents": list(eligible),
            "recommend_by": by,
        }

    finalized = _agent_id(finalized_agent)
    if finalized is not None and finalized in eligible:
        return result(finalized, "finalized")
    manual = _agent_id(manual_selected_agent)
    if manual is not None and manual in eligible:
        return result(manual, "manual")
    selected = _agent_id(selected_agent)
    if selected is not None and selected in automatic:
        return result(selected, "selected")
    if select_best_fn is not None and automatic:
        best = _agent_id(select_best_fn(list(automatic), by))
        if best is not None and best in automatic:
            return result(best, "recommended")
    recommended = _agent_id(recommended_agent)
    if recommended is not None and recommended in automatic:
        return result(recommended, "recommended")
    if automatic:
        return result(automatic[0], "eligible")
    return result(None, "none")
