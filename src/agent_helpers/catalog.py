"""Test-catalog helpers: inventory, aggregate, validate for categorize-test-cases.

Replaces the mechanical agent stages of ``workflows/tests/categorize-test-cases.yaml``:

* ``inventory`` -- AST-scan ``test_*.py`` files, then split files into
  method-balanced batches (greedy LPT) for the classify fan-out.
* ``aggregate`` -- fold per-file classify shards into ``classification.json``
  and ``sad-path-gaps.json``.
* ``validate`` -- schema/consistency checks plus ``gate-summary.md``.

Each function returns a plain dict ready for JSON emission; failures are
reported in the body, never raised.
"""

from __future__ import annotations

import ast
import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from core.gitutil import run_git

PASS = "PASS"  # nosec B105 - verdict label, not a secret
FAIL = "FAIL"
WARN = "WARN"

SUGGESTED_SAD_CASES = [
    "malformed / invalid input raises or exits non-zero",
    "missing required field or argument",
    "empty / boundary input",
]
EXAMPLES_PER_GAP = 5
TOP_GAPS = 15
HIGH_SIGNAL_HAPPY = 5
MAX_EXAMPLES = 20
VALID_CATEGORIES = frozenset({"happy", "sad", "unassigned"})
TEST_PREFIX = "test_"

_NON_SLUG = re.compile(r"\W", re.ASCII)


# ---------------------------------------------------------------------------
# inventory
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MethodRef:
    file: str
    cls: str | None
    method: str
    line: int


class _MethodVisitor(ast.NodeVisitor):
    """Collect ``test_*`` defs at module level or inside classes (not nested defs)."""

    def __init__(self, file: str) -> None:
        self.file = file
        self.found: list[MethodRef] = []
        self._classes: list[str] = []

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._classes.append(node.name)
        self.generic_visit(node)
        self._classes.pop()

    def _record(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        if node.name.startswith(TEST_PREFIX):
            cls = self._classes[-1] if self._classes else None
            self.found.append(MethodRef(self.file, cls, node.name, node.lineno))

    visit_FunctionDef = _record
    visit_AsyncFunctionDef = _record


def _rel_path(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def scan_methods(tests_dir: Path, root: Path) -> tuple[list[MethodRef], list[dict[str, str]]]:
    """Return ``(methods, parse_errors)`` for every ``test_*.py`` under ``tests_dir``."""
    methods: list[MethodRef] = []
    errors: list[dict[str, str]] = []
    files = sorted(p for p in tests_dir.rglob("test_*.py") if p.is_file())
    for path in files:
        rel = _rel_path(path, root)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        except (SyntaxError, ValueError, OSError) as exc:
            errors.append({"file": rel, "error": f"{type(exc).__name__}: {exc}"})
            continue
        visitor = _MethodVisitor(rel)
        visitor.visit(tree)
        methods.extend(visitor.found)
    methods.sort(key=lambda m: (m.file, m.line, m.method))
    return methods, errors


def file_slug(file: str) -> str:
    return file.replace("/", "_").replace(".", "_")


def unique_slugs(files: list[str]) -> dict[str, str]:
    """Map each file to its slug; a colliding slug gets a short stable hash suffix."""
    owners: dict[str, list[str]] = {}
    for f in files:
        owners.setdefault(file_slug(f), []).append(f)
    out: dict[str, str] = {}
    for slug, group in owners.items():
        for f in group:
            out[f] = slug if len(group) == 1 else f"{slug}_{sha256(f.encode()).hexdigest()[:6]}"
    return out


def balance_batches(counts: dict[str, int], method_budget: int) -> list[list[str]]:
    """Greedy LPT: files by (count desc, path) into ceil(total/budget) batches.

    A file is never split. Ties go to the lowest batch index. Empty batches
    (a file larger than the budget) are dropped and the rest renumbered.
    """
    total = sum(counts.values())
    n = max(1, math.ceil(total / method_budget))
    loads = [0] * n
    bins: list[list[str]] = [[] for _ in range(n)]
    for file in sorted(counts, key=lambda f: (-counts[f], f)):
        idx = min(range(n), key=lambda i: (loads[i], i))
        bins[idx].append(file)
        loads[idx] += counts[file]
    return [sorted(b) for b in bins if b]


def inventory(tests_dir: str, method_budget: int, out_dir: str) -> dict[str, Any]:
    """Write test-methods.json and batch-list.json under ``out_dir``."""
    root = Path.cwd().resolve()
    methods, errors = scan_methods(Path(tests_dir), root)
    counts = Counter(m.file for m in methods)
    slugs = unique_slugs(sorted(counts))
    batches = balance_batches(dict(counts), method_budget)
    items: list[dict[str, Any]] = [
        {
            "batch": i,
            "method_count": sum(counts[f] for f in files),
            "files": [{"file": f, "slug": slugs[f]} for f in files],
        }
        for i, files in enumerate(batches)
    ]
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rows = [{"file": m.file, "cls": m.cls, "method": m.method, "line": m.line} for m in methods]
    _write_json(out / "test-methods.json", {"methods": rows, "parse_errors": errors})
    _write_json(out / "batch-list.json", {"items": items})
    sizes = [it["method_count"] for it in items]
    return {
        "total_methods": len(methods),
        "files": len(counts),
        "batches": len(items),
        "method_budget": method_budget,
        "min_batch_methods": min(sizes, default=0),
        "max_batch_methods": max(sizes, default=0),
        "parse_errors": errors,
        "out_dir": str(out),
    }


# ---------------------------------------------------------------------------
# shared IO
# ---------------------------------------------------------------------------


def _write_json(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def head_sha(repo: str | None) -> str | None:
    run = run_git(["rev-parse", "HEAD"], cwd=repo)
    return run.stdout.strip() if run.ok and run.stdout.strip() else None


# ---------------------------------------------------------------------------
# aggregate
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Entry:
    """One classified method from a shard, flagged by inventory membership."""

    file: str
    cls: str | None
    method: str
    line: int | None
    categories: tuple[str, ...]
    reason: str
    targets: tuple[tuple[str, str, str], ...]  # (module, symbol, confidence)
    in_inventory: bool

    @property
    def unassigned_only(self) -> bool:
        return self.categories == ("unassigned",)

    @property
    def valid_categories(self) -> bool:
        return bool(self.categories) and all(c in VALID_CATEGORIES for c in self.categories)


def canonical_module(module: str) -> str:
    mod = module.strip()
    if mod.startswith("src/"):
        mod = mod[4:]
    if mod.endswith(".py"):
        mod = mod[:-3]
    return mod.replace("/", ".")


def gap_slug(module: str, symbol: str) -> str:
    return _NON_SLUG.sub("_", f"{module}__{symbol}").strip("_")


def _targets(raw: object) -> tuple[tuple[str, str, str], ...]:
    out: list[tuple[str, str, str]] = []
    for t in raw if isinstance(raw, list) else []:
        if isinstance(t, dict) and t.get("module") and t.get("symbol"):
            out.append(
                (canonical_module(str(t["module"])), str(t["symbol"]), str(t.get("confidence")))
            )
    return tuple(out)


@dataclass
class ShardData:
    entries: list[Entry]
    skipped: int
    shard_files: list[str]
    bad_shards: list[dict[str, str]]


def _read_shard(path: Path) -> tuple[str, list[Any]]:
    """Return ``(file, methods)``; raise ``ValueError``/``OSError`` on a bad shard."""
    data = _read_json(path)
    if not isinstance(data, dict):
        raise ValueError(f"shard is {type(data).__name__}, expected an object")
    methods = data.get("methods") or []
    if not isinstance(methods, list):
        raise ValueError(f"'methods' is {type(methods).__name__}, expected a list")
    return str(data.get("file", "")), methods


def _make_entry(file: str, m: dict[str, Any], name: str, in_inventory: bool) -> Entry:
    raw_cats = m.get("categories")
    cats = tuple(str(c) for c in raw_cats) if isinstance(raw_cats, list) else ()
    return Entry(
        file,
        m.get("cls"),
        name,
        m.get("line"),
        cats,
        str(m.get("reason") or ""),
        _targets(m.get("targets")),
        in_inventory,
    )


def _collect_methods(
    file: str,
    methods: list[Any],
    inv_keys: set[tuple[str, str | None, str]],
    seen: set[tuple[str, str | None, str]],
    entries: list[Entry],
) -> int:
    """Append one shard's new test_* entries to ``entries``; return how many were skipped."""
    skipped = 0
    for m in methods:
        name = m.get("method") if isinstance(m, dict) else None
        if not isinstance(name, str) or not name.startswith(TEST_PREFIX):
            skipped += 1
            continue
        key = (file, m.get("cls"), name)
        if key in seen:
            continue
        seen.add(key)
        entries.append(_make_entry(file, m, name, key in inv_keys))
    return skipped


def load_shards(shard_dir: Path, inv_keys: set[tuple[str, str | None, str]]) -> ShardData:
    """Read shards in filename order; dedupe on (file, cls, method); drop non-test entries.

    An unreadable or malformed shard is recorded in ``bad_shards``, never raised.
    """
    entries: list[Entry] = []
    seen: set[tuple[str, str | None, str]] = set()
    skipped = 0
    shard_files: list[str] = []
    bad_shards: list[dict[str, str]] = []
    for path in sorted(shard_dir.glob("*.json")):
        try:
            file, methods = _read_shard(path)
        except (OSError, ValueError) as exc:
            bad_shards.append({"shard": path.name, "error": f"{type(exc).__name__}: {exc}"})
            continue
        shard_files.append(file)
        skipped += _collect_methods(file, methods, inv_keys, seen, entries)
    return ShardData(entries, skipped, shard_files, bad_shards)


def _classification(entries: list[Entry], skipped: int, shard_files: list[str]) -> dict[str, Any]:
    own = [e for e in entries if e.in_inventory]
    by_file: dict[str, Counter[str]] = {}
    for e in own:
        c = by_file.setdefault(e.file, Counter())
        c["happy"] += "happy" in e.categories
        c["sad"] += "sad" in e.categories
        c["unassigned"] += e.unassigned_only
    unassigned = [
        {"file": e.file, "cls": e.cls, "method": e.method, "line": e.line, "reason": e.reason}
        for e in sorted(own, key=lambda e: e.file)
        if e.unassigned_only
    ]
    return {
        "totals": {
            "happy": sum(c["happy"] for c in by_file.values()),
            "sad": sum(c["sad"] for c in by_file.values()),
            "unassigned": len(unassigned),
            "methods": len(entries),
            "files": len(set(shard_files)),
        },
        "by_file": [
            {"file": f, "happy": c["happy"], "sad": c["sad"], "unassigned": c["unassigned"]}
            for f, c in sorted(by_file.items())
        ],
        "unassigned": unassigned,
        "non_test_methods_skipped": skipped,
        "inherited_entries_not_in_file_ast": len(entries) - len(own),
    }


@dataclass
class _SymbolAcc:
    happy: list[tuple[Entry, str]]  # (entry, confidence)
    sad: int = 0


def _gap_items(entries: list[Entry]) -> tuple[list[dict[str, Any]], int, int]:
    """Return ``(items, distinct_symbols, symbols_seen_only_via_unassigned)``."""
    acc: dict[tuple[str, str], _SymbolAcc] = {}
    for e in entries:
        for module, symbol, conf in e.targets:
            rec = acc.setdefault((module, symbol), _SymbolAcc([]))
            if "happy" in e.categories:
                rec.happy.append((e, conf))
            if "sad" in e.categories:
                rec.sad += 1
    evidenced = {k: v for k, v in acc.items() if v.happy or v.sad}
    gaps = {k: v for k, v in evidenced.items() if v.happy and not v.sad}
    items: list[dict[str, Any]] = []
    used: set[str] = set()
    for (module, symbol), rec in sorted(gaps.items(), key=lambda kv: (-len(kv[1].happy), kv[0])):
        slug = gap_slug(module, symbol)
        if slug in used:
            slug = f"{slug}_{sha256(f'{module}:{symbol}'.encode()).hexdigest()[:6]}"
        used.add(slug)
        files = Counter(e.file for e, _ in rec.happy)
        items.append(
            {
                "slug": slug,
                "module": module,
                "symbol": symbol,
                "test_file": files.most_common(1)[0][0],
                "happy_test_count": len(rec.happy),
                "happy_examples": sorted({e.method for e, _ in rec.happy})[:EXAMPLES_PER_GAP],
                "only_inherited_coverage": all(not e.in_inventory for e, _ in rec.happy),
                "only_low_confidence": all(c == "low" for _, c in rec.happy),
                "suggested_sad_cases": list(SUGGESTED_SAD_CASES),
            }
        )
    return items, len(evidenced), len(acc) - len(evidenced)


def reconcile(
    inv: Inventory,
    shards: ShardData,
) -> dict[str, Any]:
    """Compare the inventory and batch list against what the shards cover."""
    inv_methods, entries = inv.methods, shards.entries
    classified = {(e.file, e.cls, e.method) for e in entries}
    unclassified = [
        {k: m.get(k) for k in ("file", "cls", "method", "line")}
        for m in inv_methods
        if (m["file"], m.get("cls"), m["method"]) not in classified
    ]
    elsewhere = {m["method"] for m in inv_methods}
    extras = [e for e in entries if not e.in_inventory]
    inherited = sum(1 for e in extras if e.method in elsewhere)
    missing_shards = sorted(set(inv.batch_files) - set(shards.shard_files))
    invalid = [e for e in entries if not e.valid_categories]
    return {
        "inventoried_methods": len(inv_methods),
        "classified_entries": len(entries),
        "inventoried_without_classification": {"count": len(unclassified), "items": unclassified},
        "shard_entries_not_in_inventory": {
            "count": len(extras),
            "inherited": inherited,
            "other": len(extras) - inherited,
        },
        "batch_files_without_shard": {"count": len(missing_shards), "items": missing_shards},
        "invalid_category_entries": {
            "count": len(invalid),
            "examples": [
                {"file": e.file, "cls": e.cls, "method": e.method, "categories": list(e.categories)}
                for e in invalid[:MAX_EXAMPLES]
            ],
        },
        "bad_shards": {"count": len(shards.bad_shards), "items": shards.bad_shards},
        "inventory_parse_errors": {
            "count": len(inv.parse_errors),
            "items": inv.parse_errors[:MAX_EXAMPLES],
        },
    }


@dataclass
class Inventory:
    methods: list[dict[str, Any]]
    batch_files: list[str]
    parse_errors: list[dict[str, Any]]

    @property
    def keys(self) -> set[tuple[str, str | None, str]]:
        return {(m["file"], m.get("cls"), m["method"]) for m in self.methods}


def _read_object(path: Path) -> dict[str, Any]:
    """Read a JSON file that must hold an object; raise ``ValueError`` otherwise."""
    data = _read_json(path)
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} is {type(data).__name__}, expected an object")
    return data


def _load_inventory(outputs: Path) -> Inventory:
    """Load test-methods.json (+ batch-list.json); raise ``ValueError``/``OSError`` if malformed."""
    data = _read_object(outputs / "test-methods.json")
    methods = data.get("methods", [])
    if not isinstance(methods, list) or not all(
        isinstance(m, dict) and "file" in m and "method" in m for m in methods
    ):
        raise ValueError("test-methods.json 'methods' must be a list of {file, cls, method}")
    batch_path = outputs / "batch-list.json"
    items = _read_object(batch_path).get("items", []) if batch_path.is_file() else []
    if not isinstance(items, list):
        raise ValueError("batch-list.json 'items' must be a list")
    files = [
        f["file"]
        for it in items
        if isinstance(it, dict)
        for f in it.get("files", [])
        if isinstance(f, dict) and "file" in f
    ]
    return Inventory(methods, files, data.get("parse_errors") or [])


def aggregate(workspace: str, repo: str | None = None) -> dict[str, Any]:
    """Write classification.json and sad-path-gaps.json under ``<workspace>/outputs``."""
    outputs = Path(workspace) / "outputs"
    try:
        inv = _load_inventory(outputs)
    except (OSError, ValueError) as exc:
        return {"error": f"unreadable inventory: {type(exc).__name__}: {exc}"}
    shards = load_shards(outputs / "shards", inv.keys)
    classification = _classification(shards.entries, shards.skipped, shards.shard_files)
    classification["reconciliation"] = reconcile(inv, shards)
    items, distinct, unassigned_only = _gap_items(shards.entries)
    gaps = {
        "items": items,
        "gap_count": len(items),
        "distinct_symbols": distinct,
        "skipped_unassigned_only": unassigned_only,
        "source_sha": head_sha(repo),
    }
    _write_json(outputs / "classification.json", classification)
    _write_json(outputs / "sad-path-gaps.json", gaps)
    return {
        "totals": classification["totals"],
        "gap_count": len(items),
        "distinct_symbols": distinct,
        "reconciliation": {
            "inventoried_without_classification": classification["reconciliation"][
                "inventoried_without_classification"
            ]["count"],
            "batch_files_without_shard": classification["reconciliation"][
                "batch_files_without_shard"
            ]["count"],
            "invalid_category_entries": classification["reconciliation"][
                "invalid_category_entries"
            ]["count"],
            "bad_shards": classification["reconciliation"]["bad_shards"]["count"],
        },
    }


# ---------------------------------------------------------------------------
# validate
# ---------------------------------------------------------------------------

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
    detail = (
        f"unclassified_methods={miss} batch_files_without_shard={nofile} "
        f"bad_shards={bad} inventory_parse_errors={parse} "
        f"info: extra_entries={extra['count']} (inherited={extra['inherited']} other={extra['other']})"
    )
    return _check("6", FAIL if miss or nofile or bad or parse else PASS, detail)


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
        gaps = _read_json(outputs / "sad-path-gaps.json")
        cls = _read_json(outputs / "classification.json")
        inv = _load_inventory(outputs)
    except (OSError, ValueError) as exc:
        check = _check("0", FAIL, f"unreadable inputs: {type(exc).__name__}: {exc}")
        return {"passed": False, "checks": [check]}
    shards = load_shards(outputs / "shards", inv.keys)
    rec = reconcile(inv, shards)
    raw_items = gaps.get("items") if isinstance(gaps, dict) else None
    items: list[Any] = raw_items if isinstance(raw_items, list) else []
    c2, c3 = _check_items(items, root)
    checks = [
        _check_gaps_shape(gaps),
        c2,
        c3,
        _check_totals(cls, rec),
        _check_sha(gaps, head_sha(str(root))),
        _check_reconciliation(rec),
    ]
    passed = all(c["status"] != FAIL for c in checks)
    # Checks 1 and 4 already FAIL a non-object file; render from {} so the
    # gate summary is still written for the human to read.
    cls_obj = cls if isinstance(cls, dict) else {}
    gaps_obj = gaps if isinstance(gaps, dict) else {}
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
