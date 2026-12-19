"""Convenience orchestration helpers for Outlook commands."""

from __future__ import annotations

from .auth_commands import (
    run_outlook_auth_device_code,
    run_outlook_auth_ensure,
    run_outlook_auth_poll,
    run_outlook_auth_validate,
)

# The pipeline classes below are referenced by name through _PIPELINES and
# resolved via globals(), so ruff cannot see the usage. They must stay imported:
# the table depends on them, as do tests patching mail.outlook.commands.<Class>.
from .consumers import (  # noqa: F401
    OutlookCalendarAddConsumer,
    OutlookCalendarAddFromConfigConsumer,
    OutlookCalendarAddRecurringConsumer,
    OutlookCategoriesExportConsumer,
    OutlookCategoriesListConsumer,
    OutlookFoldersSyncConsumer,
    OutlookRulesDeleteConsumer,
    OutlookRulesExportConsumer,
    OutlookRulesListConsumer,
    OutlookRulesPlanConsumer,
    OutlookRulesSweepConsumer,
    OutlookRulesSyncConsumer,
)
from .executor import OutlookCommandExecutor
from .helpers import get_outlook_client, resolve_outlook_args
from .processors_calendar import (  # noqa: F401 — resolved by name via _PIPELINES
    OutlookCalendarAddFromConfigProcessor,
    OutlookCalendarAddProcessor,
    OutlookCalendarAddRecurringProcessor,
    OutlookCategoriesExportProcessor,
    OutlookCategoriesListProcessor,
    OutlookFoldersSyncProcessor,
)
from .processors_rules import (  # noqa: F401 — resolved by name via _PIPELINES
    OutlookRulesExportProcessor,
    OutlookRulesListProcessor,
)
from .processors_rules_plan import (  # noqa: F401 — resolved by name via _PIPELINES
    OutlookRulesPlanProcessor,
)
from .processors_rules_sweep import (  # noqa: F401 — resolved by name via _PIPELINES
    OutlookRulesDeleteProcessor,
    OutlookRulesSweepProcessor,
)
from .processors_rules_sync import (  # noqa: F401 — resolved by name via _PIPELINES
    OutlookRulesSyncProcessor,
)
from .producers import (  # noqa: F401 — resolved by name via _PIPELINES
    OutlookCalendarAddFromConfigProducer,
    OutlookCalendarAddProducer,
    OutlookCalendarAddRecurringProducer,
    OutlookCategoriesExportProducer,
    OutlookCategoriesListProducer,
    OutlookFoldersSyncProducer,
    OutlookRulesDeleteProducer,
    OutlookRulesExportProducer,
    OutlookRulesListProducer,
    OutlookRulesPlanProducer,
    OutlookRulesSweepProducer,
    OutlookRulesSyncProducer,
)

# Re-export auth commands
__all__ = [
    "run_outlook_auth_device_code",
    "run_outlook_auth_ensure",
    "run_outlook_auth_poll",
    "run_outlook_auth_validate",
]


def _cache_kwargs(args) -> dict:
    """Consumer kwargs shared by every cache-aware read command."""
    return {
        "use_cache": getattr(args, "use_cache", False),
        "cache_ttl": getattr(args, "cache_ttl", 600),
    }


# Pipeline triples for the executor-shaped commands. Classes are named as
# strings and resolved through globals() at call time so that tests patching
# `mail.outlook.commands.<Class>` still take effect.
_PIPELINES: dict[str, tuple[str, str, str]] = {
    "rules_list": (
        "OutlookRulesListConsumer",
        "OutlookRulesListProcessor",
        "OutlookRulesListProducer",
    ),
    "rules_export": (
        "OutlookRulesExportConsumer",
        "OutlookRulesExportProcessor",
        "OutlookRulesExportProducer",
    ),
    "rules_sync": (
        "OutlookRulesSyncConsumer",
        "OutlookRulesSyncProcessor",
        "OutlookRulesSyncProducer",
    ),
    "rules_plan": (
        "OutlookRulesPlanConsumer",
        "OutlookRulesPlanProcessor",
        "OutlookRulesPlanProducer",
    ),
    "rules_delete": (
        "OutlookRulesDeleteConsumer",
        "OutlookRulesDeleteProcessor",
        "OutlookRulesDeleteProducer",
    ),
    "rules_sweep": (
        "OutlookRulesSweepConsumer",
        "OutlookRulesSweepProcessor",
        "OutlookRulesSweepProducer",
    ),
    "categories_list": (
        "OutlookCategoriesListConsumer",
        "OutlookCategoriesListProcessor",
        "OutlookCategoriesListProducer",
    ),
    "categories_export": (
        "OutlookCategoriesExportConsumer",
        "OutlookCategoriesExportProcessor",
        "OutlookCategoriesExportProducer",
    ),
    "folders_sync": (
        "OutlookFoldersSyncConsumer",
        "OutlookFoldersSyncProcessor",
        "OutlookFoldersSyncProducer",
    ),
    "calendar_add": (
        "OutlookCalendarAddConsumer",
        "OutlookCalendarAddProcessor",
        "OutlookCalendarAddProducer",
    ),
    "calendar_add_recurring": (
        "OutlookCalendarAddRecurringConsumer",
        "OutlookCalendarAddRecurringProcessor",
        "OutlookCalendarAddRecurringProducer",
    ),
    "calendar_add_from_config": (
        "OutlookCalendarAddFromConfigConsumer",
        "OutlookCalendarAddFromConfigProcessor",
        "OutlookCalendarAddFromConfigProducer",
    ),
}


def _run_pipeline(
    command: str,
    args,
    consumer_kwargs: dict,
    producer_kwargs: dict | None = None,
) -> int:
    """Resolve `command`'s pipeline triple and execute it against a fresh client."""
    client, err = get_outlook_client(args)
    if err:
        return err

    try:
        names = _PIPELINES[command]
    except KeyError:
        raise KeyError(
            f"no pipeline registered for {command!r}; "
            f"known commands: {', '.join(sorted(_PIPELINES))}"
        ) from None

    resolved = []
    for name in names:
        try:
            resolved.append(globals()[name])
        except KeyError:
            raise NameError(
                f"pipeline {command!r} references {name!r}, "
                "which is not imported into mail.outlook.commands"
            ) from None

    executor = OutlookCommandExecutor(*resolved)
    return executor.execute(
        client,
        consumer_kwargs=consumer_kwargs,
        producer_kwargs=producer_kwargs,
    )


def run_outlook_rules_list(args) -> int:
    return _run_pipeline("rules_list", args, _cache_kwargs(args))


def run_outlook_rules_export(args) -> int:
    return _run_pipeline("rules_export", args, {"out_path": args.out, **_cache_kwargs(args)})


def run_outlook_rules_sync(args) -> int:
    if getattr(args, "verbose", False):
        client_id, tenant, token_path, cache_dir = resolve_outlook_args(args)
        print(
            f"[outlook rules] client_id={client_id} tenant={tenant} token={token_path or '<memory>'} cache_dir={cache_dir or ''} dry_run={bool(args.dry_run)}"
        )

    dry_run = getattr(args, "dry_run", False)
    delete_missing = getattr(args, "delete_missing", False)
    reconcile = getattr(args, "reconcile", False)
    return _run_pipeline(
        "rules_sync",
        args,
        {
            "config_path": args.config,
            "dry_run": dry_run,
            "delete_missing": delete_missing,
            "move_to_folders": getattr(args, "move_to_folders", False),
            "verbose": getattr(args, "verbose", False),
            "reconcile": reconcile,
        },
        {"dry_run": dry_run, "delete_missing": delete_missing, "reconcile": reconcile},
    )


def run_outlook_rules_plan(args) -> int:
    reconcile = getattr(args, "reconcile", False)
    return _run_pipeline(
        "rules_plan",
        args,
        {
            "config_path": args.config,
            "move_to_folders": getattr(args, "move_to_folders", False),
            "reconcile": reconcile,
            **_cache_kwargs(args),
        },
        {"reconcile": reconcile},
    )


def run_outlook_rules_delete(args) -> int:
    return _run_pipeline("rules_delete", args, {"rule_id": args.id})


def run_outlook_rules_sweep(args) -> int:
    dry_run = getattr(args, "dry_run", False)
    return _run_pipeline(
        "rules_sweep",
        args,
        {
            "config_path": args.config,
            "dry_run": dry_run,
            "move_to_folders": getattr(args, "move_to_folders", False),
            "clear_cache": getattr(args, "clear_cache", False),
            "days": getattr(args, "days", 30),
            "top": getattr(args, "top", 25),
            "pages": getattr(args, "pages", 2),
        },
        {"dry_run": dry_run},
    )


def run_outlook_categories_list(args) -> int:
    return _run_pipeline("categories_list", args, _cache_kwargs(args))


def run_outlook_categories_export(args) -> int:
    return _run_pipeline("categories_export", args, {"out_path": args.out, **_cache_kwargs(args)})


def _create_category(client, spec: dict, name: str, dry_run: bool) -> None:
    """Create (or preview creating) a category."""
    if dry_run:
        print(f"Would create category: {name}")
    else:
        client.create_label(**spec)
        print(f"Created category: {name}")


def _update_category(client, cur: dict, upd: dict, name: str, dry_run: bool) -> None:
    """Update (or preview updating) a category."""
    if dry_run:
        print(f"Would update category: {name}")
    else:
        client.update_label(cur.get("id", ""), upd)
        print(f"Updated category: {name}")


def _sync_one_category(client, spec: dict, existing: dict, dry_run: bool) -> tuple:
    """Sync a single category spec. Returns (created_delta, updated_delta)."""
    name = spec.get("name")
    if not name:
        return 0, 0
    if name not in existing:
        _create_category(client, spec, name, dry_run)
        return 1, 0
    cur = existing[name]
    if spec.get("color") and spec.get("color") != cur.get("color"):
        _update_category(client, cur, {"name": name, "color": spec["color"]}, name, dry_run)
        return 0, 1
    return 0, 0


def run_outlook_categories_sync(args) -> int:
    """Create/update Outlook categories from a labels YAML file."""
    client, err = get_outlook_client(args)
    if err:
        return err

    from core.yamlio import load_config

    from ..dsl import normalize_labels_for_outlook

    doc = load_config(args.config)
    base = doc.get("labels") or []
    desired = normalize_labels_for_outlook(base)
    existing = {lbl.get("name", ""): lbl for lbl in client.list_labels()}
    dry_run = getattr(args, "dry_run", False)

    created = updated = 0
    for spec in desired:
        c, u = _sync_one_category(client, spec, existing, dry_run)
        created += c
        updated += u

    print(f"Sync complete. Created: {created}, Updated: {updated}")
    return 0


def run_outlook_folders_sync(args) -> int:
    dry_run = getattr(args, "dry_run", False)
    return _run_pipeline(
        "folders_sync",
        args,
        {"config_path": args.config, "dry_run": dry_run},
        {"dry_run": dry_run},
    )


def run_outlook_calendar_add(args) -> int:
    return _run_pipeline(
        "calendar_add",
        args,
        {
            "subject": args.subject,
            "start_iso": args.start,
            "end_iso": args.end,
            "calendar_name": getattr(args, "calendar", None),
            "tz": getattr(args, "tz", None),
            "body_html": getattr(args, "body_html", None),
            "all_day": getattr(args, "all_day", False),
            "location": getattr(args, "location", None),
            "no_reminder": getattr(args, "no_reminder", False),
        },
    )


def run_outlook_calendar_add_recurring(args) -> int:
    if not (args.until or args.count):
        print("Provide either --until (YYYY-MM-DD) or --count for the recurrence range")
        return 2
    if args.repeat == "weekly" and not args.byday:
        print("For weekly recurrence, provide --byday like MO,WE,FR")
        return 2

    byday = None
    if getattr(args, "byday", None):
        byday = [s.strip() for s in str(args.byday).split(",") if s.strip()]

    return _run_pipeline(
        "calendar_add_recurring",
        args,
        {
            "subject": args.subject,
            "start_time": args.start_time,
            "end_time": args.end_time,
            "repeat": args.repeat,
            "range_start": args.range_start,
            "calendar_name": getattr(args, "calendar", None),
            "tz": getattr(args, "tz", None),
            "interval": getattr(args, "interval", 1),
            "byday": byday,
            "until": getattr(args, "until", None),
            "count": getattr(args, "count", None),
            "body_html": getattr(args, "body_html", None),
            "location": getattr(args, "location", None),
            "exdates": [
                s.strip() for s in str(getattr(args, "exdates", "") or "").split(",") if s.strip()
            ]
            or None,
            "no_reminder": getattr(args, "no_reminder", False),
        },
    )


def _print_message_result(m: dict) -> None:
    """Print a single message search result."""
    att = " 📎" if m.get("has_attachments") else ""
    print(f"[{m['received'][:10]}]{att} {m['subject']!r}  —  {m['from']}")
    if m.get("snippet"):
        print(f"   {m['snippet'][:120]}")


def _resolve_after_date(days, after) -> str:
    """Compute 'after' ISO date from days offset if not already set."""
    if days and not after:
        import datetime

        return (datetime.date.today() - datetime.timedelta(days=int(days))).isoformat()
    return after


def run_outlook_messages_search(args) -> int:
    client, err = get_outlook_client(args)
    if err:
        return err

    query = getattr(args, "query", "") or ""
    top = getattr(args, "top", 50) or 50
    pages = getattr(args, "pages", 3) or 3
    after = _resolve_after_date(getattr(args, "days", None), getattr(args, "after", None))
    sender = getattr(args, "sender", None)
    as_json = getattr(args, "json", False)
    only_inbox = getattr(args, "only_inbox", False)

    if not query and not sender:
        print("Provide --query or --sender to filter messages")
        return 1

    msgs = client.search_messages(
        query=query, top=top, pages=pages, after=after, sender=sender, only_inbox=only_inbox
    )

    if as_json:
        from core.cli_output import emit_one

        emit_one(msgs)
    else:
        for m in msgs:
            _print_message_result(m)
    return 0


def _prune_one_empty_rule(client, rule: dict, dry_run: bool) -> bool:
    """Delete (or preview deleting) a single empty rule. Returns True if it counted as deleted."""
    rid = rule.get("id")
    if not rid:
        return False
    if dry_run:
        print(f"Would delete empty rule: {rid}")
    else:
        client.delete_filter(rid)
        print(f"Deleted empty rule: {rid}")
    return True


def run_outlook_rules_prune_empty(args) -> int:
    """Delete Outlook inbox rules that have no conditions and no actions."""
    client, err = get_outlook_client(args)
    if err:
        return err

    dry_run = getattr(args, "dry_run", False)
    rules = client.list_filters()

    empty = [r for r in rules if not r.get("criteria") and not r.get("action")]
    if not empty:
        print("No empty rules found.")
        return 0

    deleted = sum(1 for r in empty if _prune_one_empty_rule(client, r, dry_run))

    action = "Would delete" if dry_run else "Deleted"
    print(f"{action} {deleted} empty rule(s).")
    return 0


def _resolve_summarize_msg_id(client, args) -> tuple[str | None, int | None]:
    """Resolve the target message id from --id or --query. Returns (msg_id, error_code)."""
    msg_id = getattr(args, "id", None)
    if msg_id:
        return msg_id, None
    query = (getattr(args, "query", None) or "").strip()
    if not query:
        print("Provide --id or --query to identify a message")
        return None, 1
    top = getattr(args, "top", 5) or 5
    pages = getattr(args, "pages", 1) or 1
    results = client.search_messages(query=query, top=int(top), pages=int(pages))
    if not results:
        print("No message found matching query")
        return None, 1
    return results[0]["id"], None


def _extract_summarize_body_text(msg: dict) -> str:
    """Strip HTML tags and collapse whitespace in a message body/preview."""
    import re

    body_content = (msg.get("body") or {}).get("content") or msg.get("bodyPreview") or ""
    text = re.sub(r"<[^>]+>", " ", body_content)
    return re.sub(r"\s+", " ", text).strip()


def _format_summarize_output(msg: dict, summary: str) -> str:
    """Format the header + summary block printed/written for a summarized message."""
    subject = msg.get("subject", "")
    received = (msg.get("receivedDateTime") or "")[:10]
    addr = (msg.get("from") or {}).get("emailAddress", {})
    from_str = f"{addr.get('name', '')} <{addr.get('address', '')}>"
    return f"[{received}] {subject!r} from {from_str}\n{summary}"


def _write_summarize_output(out_path: str, output: str) -> None:
    from pathlib import Path

    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(output + "\n", encoding="utf-8")
    print(f"Summary written to {out_path}")


def run_outlook_messages_summarize(args) -> int:
    """Summarize an Outlook message identified by --id or --query."""
    client, err = get_outlook_client(args)
    if err:
        return err

    msg_id, err_code = _resolve_summarize_msg_id(client, args)
    if err_code is not None:
        return err_code

    max_words = int(getattr(args, "max_words", 120) or 120)
    msg = client.get_message(msg_id, select_body=True)
    text = _extract_summarize_body_text(msg)

    from ..llm_adapter import summarize_text

    summary = summarize_text(text, max_words=max_words)

    output = _format_summarize_output(msg, summary)
    print(output)

    out_path = getattr(args, "out", None)
    if out_path:
        _write_summarize_output(out_path, output)

    return 0


def run_outlook_calendar_add_from_config(args) -> int:
    return _run_pipeline(
        "calendar_add_from_config",
        args,
        {
            "config_path": args.config,
            "no_reminder": getattr(args, "no_reminder", False),
        },
    )
