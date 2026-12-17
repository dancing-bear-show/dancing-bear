"""Test-catalog helpers: inventory, aggregate, validate for categorize-test-cases.

Replaces the mechanical agent stages of ``workflows/tests/categorize-test-cases.yaml``:

* ``inventory`` -- AST-scan ``test_*.py`` files, then split files into
  method-balanced batches (greedy LPT) for the classify fan-out.
* ``aggregate`` -- fold per-file classify shards into ``classification.json``
  and ``sad-path-gaps.json``.
* ``validate`` -- schema/consistency checks plus ``gate-summary.md``; lives in
  :mod:`agent_helpers.catalog_gate`.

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


def read_json(path: Path) -> Any:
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
    malformed: list[dict[str, Any]]


def _read_shard(path: Path) -> tuple[str, list[Any]]:
    """Return ``(file, methods)``; raise ``ValueError``/``OSError`` on a bad shard."""
    data = read_json(path)
    if not isinstance(data, dict):
        raise ValueError(f"shard is {type(data).__name__}, expected an object")
    methods = data.get("methods") or []
    if not isinstance(methods, list):
        raise ValueError(f"'methods' is {type(methods).__name__}, expected a list")
    return str(data.get("file", "")), methods


def _target_problem(m: dict[str, Any]) -> str | None:
    """Describe a malformed ``targets`` value, or ``None`` when it is absent or well formed."""
    if "targets" not in m:
        return None
    raw = m["targets"]
    if not isinstance(raw, list):
        return f"targets is {type(raw).__name__}, expected a list"
    bad = sum(1 for t in raw if not (isinstance(t, dict) and t.get("module") and t.get("symbol")))
    return f"{bad} target(s) missing module/symbol" if bad else None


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
    malformed: list[dict[str, Any]],
) -> int:
    """Append one shard's new test_* entries to ``entries``; return how many were skipped."""
    skipped = 0
    for m in methods:
        name = m.get("method") if isinstance(m, dict) else None
        if not isinstance(name, str) or not name.startswith(TEST_PREFIX):
            skipped += 1
            continue
        cls = m.get("cls")
        if cls is not None and not isinstance(cls, str):
            problem = f"cls is {type(cls).__name__}, expected a string or null"
            malformed.append({"file": file, "method": name, "problem": problem})
            continue
        key = (file, cls, name)
        if key in seen:
            continue
        seen.add(key)
        target_problem = _target_problem(m)
        if target_problem:
            malformed.append({"file": file, "method": name, "problem": target_problem})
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
    malformed: list[dict[str, Any]] = []
    for path in sorted(shard_dir.glob("*.json")):
        try:
            file, methods = _read_shard(path)
        except (OSError, ValueError) as exc:
            bad_shards.append({"shard": path.name, "error": f"{type(exc).__name__}: {exc}"})
            continue
        shard_files.append(file)
        skipped += _collect_methods(file, methods, inv_keys, seen, entries, malformed)
    return ShardData(entries, skipped, shard_files, bad_shards, malformed)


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
        "malformed_entries": {
            "count": len(shards.malformed),
            "examples": shards.malformed[:MAX_EXAMPLES],
        },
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
    data = read_json(path)
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} is {type(data).__name__}, expected an object")
    return data


def load_inventory(outputs: Path) -> Inventory:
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
        inv = load_inventory(outputs)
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
