"""Gate checks for categorize-test-cases: ``validate`` and ``gate-summary.md``.

Reads what :mod:`agent_helpers.catalog` wrote (the gap matrix, the classification
report, the inventory and the shards), runs checks 0-6 and renders the summary
the human gate reviews. Failures are reported in the body, never raised.

Catalog functions are called through the module (``_cat.head_sha``) so a test
patching ``agent_helpers.catalog.head_sha`` also takes effect here.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from . import catalog as _cat
from .catalog import FAIL, HIGH_SIGNAL_HAPPY, PASS, TEST_PREFIX, TOP_GAPS, WARN

_REQUIRED_ITEM_FIELDS = (
    "slug",
    "module",
    "symbol",
    "test_file",
    "happy_test_count",
    "suggested_sad_cases",
)


def _check(cid: str, status: str, detail: str) -> dict[str, str]:
    return {"id": cid, "status": status, "detail": detail}


def _item_problems(item: dict[str, Any], root: Path) -> list[str]:
    problems = [f"missing {k}" for k in _REQUIRED_ITEM_FIELDS if not item.get(k)]
    module = str(item.get("module", ""))
    if "/" in module or module.endswith(".py"):
        problems.append("module not dotted")
    test_file = str(item.get("test_file", ""))
    if test_file and not (root / test_file).is_file():
        problems.append("test_file missing on disk")
    if test_file and not Path(test_file).name.startswith(TEST_PREFIX):
        problems.append("test_file is not a test_*.py file (abstract base?)")
    if int(item.get("happy_test_count") or 0) < 1:
        problems.append("happy_test_count < 1")
    return problems


def _check_gaps_shape(gaps: Any) -> dict[str, str]:
    if not isinstance(gaps, dict) or not isinstance(gaps.get("items"), list):
        return _check("1", FAIL, "sad-path-gaps.json is not a dict with an items list")
    n, count = len(gaps["items"]), gaps.get("gap_count")
    status = PASS if count == n else FAIL
    return _check("1", status, f"gap_count={count} len(items)={n}")


def _check_items(items: list[Any], root: Path) -> tuple[dict[str, str], dict[str, str]]:
    bad = {i: _item_problems(it, root) for i, it in enumerate(items) if isinstance(it, dict)}
    bad = {i: p for i, p in bad.items() if p}
    non_dict = sum(1 for it in items if not isinstance(it, dict))
    detail = f"items_with_problems={len(bad) + non_dict}"
    if bad:
        first = min(bad)
        detail += f" (first: #{first} {items[first].get('slug')}: {'; '.join(bad[first])})"
    slugs = Counter(str(it.get("slug")) for it in items if isinstance(it, dict))
    dupes = sorted(s for s, n in slugs.items() if n > 1)
    c2 = _check("2", FAIL if bad or non_dict else PASS, detail)
    c3 = _check(
        "3",
        FAIL if dupes else PASS,
        f"collisions={len(dupes)}" + (f" ({dupes[:3]})" if dupes else ""),
    )
    return c2, c3


def _check_totals(cls: Any, rec: dict[str, Any]) -> dict[str, str]:
    if not isinstance(cls, dict) or not isinstance(cls.get("totals"), dict):
        return _check("4", FAIL, "classification.json has no totals")
    rows = cls.get("by_file", [])
    sums = {k: sum(int(r.get(k, 0)) for r in rows) for k in ("happy", "sad", "unassigned")}
    totals = {k: int(cls["totals"].get(k, 0)) for k in sums}
    invalid = rec["invalid_category_entries"]["count"]
    ok = sums == totals and invalid == 0
    detail = (
        f"by_file h/s/u = {sums['happy']}/{sums['sad']}/{sums['unassigned']}; "
        f"totals h/s/u = {totals['happy']}/{totals['sad']}/{totals['unassigned']}; "
        f"invalid_category_entries={invalid}; "
        f"non_test_methods_skipped={cls.get('non_test_methods_skipped', 'missing')}"
    )
    return _check("4", PASS if ok else FAIL, detail)


def _check_sha(gaps: Any, head: str | None) -> dict[str, str]:
    sha = gaps.get("source_sha") if isinstance(gaps, dict) else None
    if not sha:
        return _check("5", FAIL, "source_sha missing")
    if head is None:
        return _check("5", WARN, "HEAD unresolvable; cannot compare")
    if sha != head:
        return _check("5", WARN, f"tree moved: matrix={sha[:12]} HEAD={head[:12]}")
    return _check("5", PASS, f"matrix={sha[:12]} HEAD={head[:12]}")


def _check_reconciliation(rec: dict[str, Any]) -> dict[str, str]:
    miss = rec["inventoried_without_classification"]["count"]
    nofile = rec["batch_files_without_shard"]["count"]
    extra = rec["shard_entries_not_in_inventory"]
    bad = rec["bad_shards"]["count"]
    parse = rec["inventory_parse_errors"]["count"]
    malformed = rec["malformed_entries"]["count"]
    detail = (
        f"unclassified_methods={miss} batch_files_without_shard={nofile} "
        f"bad_shards={bad} malformed_entries={malformed} inventory_parse_errors={parse} "
        f"info: extra_entries={extra['count']} (inherited={extra['inherited']} other={extra['other']})"
    )
    return _check("6", FAIL if any((miss, nofile, bad, malformed, parse)) else PASS, detail)


def _pkg(module: str) -> str:
    return module.split(".", 1)[0]


def render_summary(
    workspace: str,
    checks: list[dict[str, str]],
    cls: dict[str, Any],
    gaps: dict[str, Any],
    rec: dict[str, Any],
) -> str:
    items = gaps.get("items", [])
    totals = cls.get("totals", {})
    sha = str(gaps.get("source_sha") or "")
    high = [
        i
        for i in items
        if i.get("happy_test_count", 0) >= HIGH_SIGNAL_HAPPY
        and not i.get("only_low_confidence")
        and not i.get("only_inherited_coverage")
    ]
    methods = totals.get("methods", 0)
    sad_ratio = 100.0 * totals.get("sad", 0) / methods if methods else 0.0
    lines = [
        "# Gate summary - categorize-test-cases",
        "",
        f"Workspace: `{workspace}`",
        f"Matrix SHA: `{sha}`",
        "",
        "## Validation checks",
        "",
        "| # | result | detail |",
        "|---|--------|--------|",
        *[f"| {c['id']} | **{c['status']}** | {c['detail']} |" for c in checks],
        "",
        "## Coverage reconciliation",
        "",
        f"- inventoried methods: **{rec['inventoried_methods']}**",
        f"- classified entries: **{rec['classified_entries']}**",
        f"- inventoried methods with NO classification: **{rec['inventoried_without_classification']['count']}**",
        f"- batch files with no shard: **{rec['batch_files_without_shard']['count']}**",
        f"- shard entries not in inventory: **{rec['shard_entries_not_in_inventory']['count']}**"
        f" (name found elsewhere in inventory: {rec['shard_entries_not_in_inventory']['inherited']},"
        f" other: {rec['shard_entries_not_in_inventory']['other']})",
        "",
        "## Input problems",
        "",
        *[f"- bad shard `{b['shard']}`: {b['error']}" for b in rec["bad_shards"]["items"]],
        *[
            f"- inventory parse error `{p.get('file')}`: {p.get('error')}"
            for p in rec["inventory_parse_errors"]["items"]
        ],
        *[
            f"- invalid categories `{e['file']}` :: `{e['method']}`: {e['categories']}"
            for e in rec["invalid_category_entries"]["examples"]
        ],
        *[
            f"- malformed entry `{e['file']}` :: `{e['method']}`: {e['problem']}"
            for e in rec["malformed_entries"]["examples"]
        ],
        "",
        "## Classification totals",
        "",
        f"- happy: **{totals.get('happy')}**",
        f"- sad: **{totals.get('sad')}**",
        f"- unassigned: **{totals.get('unassigned')}**",
        f"- distinct methods: **{methods}**",
        f"- files: **{totals.get('files')}**",
        f"- sad-path ratio: **{sad_ratio:.1f}%**",
        f"- dropped (null / non-test_): {cls.get('non_test_methods_skipped')}",
        f"- entries inherited from a base class: {cls.get('inherited_entries_not_in_file_ast')}",
        "",
        "## Gap matrix",
        "",
        f"- distinct symbols seen: **{gaps.get('distinct_symbols')}**",
        f"- RAW gaps (>=1 happy, 0 sad): **{len(items)}**",
        f"- gaps resting only on low-confidence symbol guesses: **{sum(1 for i in items if i.get('only_low_confidence'))}**",
        f"- gaps whose happy coverage is only inherited: **{sum(1 for i in items if i.get('only_inherited_coverage'))}**",
        f"- gaps with only ONE happy test (weak signal): **{sum(1 for i in items if i.get('happy_test_count') == 1)}**",
        f"- **HIGH-SIGNAL gaps (>={HIGH_SIGNAL_HAPPY} happy, high-confidence, not inherited): {len(high)}**",
        "",
        "### Raw gaps by top-level package",
        "",
        "| package | gaps |",
        "|---------|-----:|",
        *[
            f"| {p} | {n} |"
            for p, n in Counter(_pkg(str(i.get("module", ""))) for i in items).most_common(15)
        ],
        "",
        f"### Top {TOP_GAPS} gaps",
        "",
        "| happy | module | symbol | test file |",
        "|------:|--------|--------|-----------|",
        *[
            f"| {i.get('happy_test_count')} | `{i.get('module')}` | `{i.get('symbol')}` | `{i.get('test_file')}` |"
            for i in items[:TOP_GAPS]
        ],
        "",
        "### Unassigned methods (for triage)",
        "",
        *[
            f"- `{u['file']}` :: `{u.get('cls') or ''}.{u['method']}` (line {u.get('line')}) - {u.get('reason', '')}"
            for u in cls.get("unassigned", [])
        ],
        "",
    ]
    return "\n".join(lines)


def validate(workspace: str, repo: str | None = None) -> dict[str, Any]:
    """Run checks 1-6, write ``gate-summary.md``, and return the verdict."""
    outputs = Path(workspace) / "outputs"
    root = Path(repo).resolve() if repo else Path.cwd().resolve()
    try:
        gaps = _cat.read_json(outputs / "sad-path-gaps.json")
        cls = _cat.read_json(outputs / "classification.json")
        inv = _cat.load_inventory(outputs)
    except (OSError, ValueError) as exc:
        check = _check("0", FAIL, f"unreadable inputs: {type(exc).__name__}: {exc}")
        return {"passed": False, "checks": [check]}
    shards = _cat.load_shards(outputs / "shards", inv.keys)
    rec = _cat.reconcile(inv, shards)
    raw_items = gaps.get("items") if isinstance(gaps, dict) else None
    items: list[Any] = raw_items if isinstance(raw_items, list) else []
    c2, c3 = _check_items(items, root)
    checks = [
        _check_gaps_shape(gaps),
        c2,
        c3,
        _check_totals(cls, rec),
        _check_sha(gaps, _cat.head_sha(str(root))),
        _check_reconciliation(rec),
    ]
    passed = all(c["status"] != FAIL for c in checks)
    # Checks 1 and 4 already FAIL a non-object file; render from {} so the
    # gate summary is still written for the human to read.
    cls_obj = cls if isinstance(cls, dict) else {}
    # Check 2 already FAILs non-object items; render only the well-formed ones.
    gaps_obj = (
        {**gaps, "items": [i for i in items if isinstance(i, dict)]}
        if isinstance(gaps, dict)
        else {}
    )
    summary = outputs / "gate-summary.md"
    summary.write_text(render_summary(workspace, checks, cls_obj, gaps_obj, rec), encoding="utf-8")
    return {
        "passed": passed,
        "checks": checks,
        "totals": cls_obj.get("totals"),
        "gap_count": len(items),
        "reconciliation": {
            "inventoried_without_classification": rec["inventoried_without_classification"][
                "count"
            ],
            "batch_files_without_shard": rec["batch_files_without_shard"]["count"],
            "extra_entries": rec["shard_entries_not_in_inventory"],
        },
        "summary_path": str(summary),
    }
