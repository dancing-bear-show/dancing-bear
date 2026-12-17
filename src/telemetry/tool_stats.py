"""Per-tool aggregation of classified tool_use events (rich-free, tui-free)."""

from telemetry.models import SessionEvent, ToolStats


def build_tool_stats(tool_events: list[SessionEvent]) -> dict[str, ToolStats]:
    """Aggregate per-tool call counts, costs, and waste counts and costs."""
    tool_stats: dict[str, ToolStats] = {}
    for evt in tool_events:
        name = evt.tool_name or "unknown"
        stat = tool_stats.setdefault(name, ToolStats(tool_name=name))
        cost = evt.cost_usd or 0.0
        stat.count += 1
        stat.cost += cost
        if evt.classification == "avoidable":
            stat.avoidable_count += 1
            stat.avoidable_cost += cost
        elif evt.classification == "review":
            stat.review_count += 1
            stat.review_cost += cost
    return tool_stats
