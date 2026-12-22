"""Tests for the config_cli pipeline: derive filters."""

import io
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import TestCase

from core.pipeline import ResultEnvelope
from mail.config_cli.pipeline_derive import (
    DeriveFiltersProcessor,
    DeriveFiltersProducer,
    # Derive filters
    DeriveFiltersRequest,
    DeriveFiltersRequestConsumer,
    DeriveFiltersResult,
)
from tests.fixtures import test_path


class DeriveFiltersTests(TestCase):
    """Tests for derive filters pipeline."""

    def test_derive_filters_consumer_returns_request(self):
        """DeriveFiltersRequestConsumer returns the request."""
        request = DeriveFiltersRequest(in_path="in.yaml", out_gmail="g.yaml", out_outlook="o.yaml")
        consumer = DeriveFiltersRequestConsumer(request)
        self.assertEqual(request, consumer.consume())

    def test_derive_filters_processor_creates_files(self):
        """DeriveFiltersProcessor creates gmail and outlook filter files."""
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = Path(tmpdir) / "filters.yaml"
            in_path.write_text(
                "filters:\n  - match:\n      from: test@example.com\n    action:\n      add: [Label]\n"
            )

            out_gmail = Path(tmpdir) / "gmail.yaml"
            out_outlook = Path(tmpdir) / "outlook.yaml"

            request = DeriveFiltersRequest(
                in_path=str(in_path),
                out_gmail=str(out_gmail),
                out_outlook=str(out_outlook),
            )
            result = DeriveFiltersProcessor().process(request)

            self.assertTrue(result.ok())
            self.assertEqual(1, result.payload.filters_count)
            self.assertTrue(out_gmail.exists())
            self.assertTrue(out_outlook.exists())

    def _derive(self, tmpdir, yaml_text):
        """Run the derive processor over yaml_text; return (gmail_doc, outlook_doc)."""
        import yaml

        in_path = Path(tmpdir) / "filters.yaml"
        in_path.write_text(yaml_text)
        out_gmail = Path(tmpdir) / "gmail.yaml"
        out_outlook = Path(tmpdir) / "outlook.yaml"

        # Mirrors the CLI default (--outlook-move-to-folders is on by default),
        # which the dataclass default does not carry.
        result = DeriveFiltersProcessor().process(
            DeriveFiltersRequest(
                in_path=str(in_path),
                out_gmail=str(out_gmail),
                out_outlook=str(out_outlook),
                outlook_move_to_folders=True,
            )
        )
        self.assertTrue(result.ok())
        return (
            yaml.safe_load(out_gmail.read_text()),
            yaml.safe_load(out_outlook.read_text()),
        )

    def test_derive_filters_outlook_derives_move_to_folder_by_default(self):
        """Without keepInInbox, Outlook gets a moveToFolder from the first add label."""
        with tempfile.TemporaryDirectory() as tmpdir:
            _, outlook = self._derive(
                tmpdir,
                "filters:\n"
                "  - match:\n"
                "      from: nintendo.net\n"
                "    action:\n"
                "      add: [Tech/Nintendo]\n",
            )
            action = outlook["filters"][0]["action"]
            self.assertEqual("Tech/Nintendo", action["moveToFolder"])

    def test_derive_filters_keep_in_inbox_suppresses_move_to_folder(self):
        """keepInInbox blocks the derived Outlook moveToFolder so mail stays in the inbox.

        The user-facing ``keepInInbox`` input marker is converted to the internal
        ``noMoveToFolder: true`` marker in the derived Outlook config.  This marker
        is consumed by the plan and sweep stages to suppress folder derivation even
        when ``move_to_folders`` is True; it is never forwarded to the Graph API
        payload (the action builders create a fresh dict and only copy known keys).
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            _, outlook = self._derive(
                tmpdir,
                "filters:\n"
                "  - match:\n"
                "      from: grafana.com\n"
                "    action:\n"
                "      add: [Tech/Grafana]\n"
                "      keepInInbox: true\n",
            )
            action = outlook["filters"][0]["action"]
            self.assertNotIn("moveToFolder", action)
            self.assertEqual(["Tech/Grafana"], action["add"])
            # The user-facing input marker is never in the derived output.
            self.assertNotIn("keepInInbox", action)
            # The internal marker IS present so the plan/sweep stage can honour it.
            self.assertTrue(action.get("noMoveToFolder"))

    def test_derive_filters_keep_in_inbox_beats_archive_on_remove_inbox(self):
        """keepInInbox wins over the derived Archive destination.

        `remove: [INBOX]` is required for this to reach the branch at all:
        `_apply_archive_on_remove_inbox` only rewrites specs whose *original*
        filter removes INBOX. Without it the branch was invoked but mutated
        nothing (verified by instrumentation: 0 specs changed), so this test was
        inert and asserted nothing about the archive path.

        With the directive present it caught a real defect. The two sibling
        derive branches disagreed: `_apply_move_to_folders` skips marked rules,
        while this branch archived them regardless. A rule carrying both
        `remove: [INBOX]` and `keepInInbox: true` therefore left the inbox
        through all three consumers (sync, plan and sweep all resolved
        Archive) even though `noMoveToFolder` was set.

        Archive is a *derived* destination, so the marker suppresses it — the
        documented contract is "suppress the derived Outlook moveToFolder"
        (config/filters_unified.example.yaml:30). An explicitly authored
        `moveToFolder` is a different case and still overrides the marker.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = Path(tmpdir) / "filters.yaml"
            in_path.write_text(
                "filters:\n"
                "  - match:\n"
                "      from: grafana.com\n"
                "    action:\n"
                "      add: [Tech/Grafana]\n"
                "      keepInInbox: true\n"
                "      remove: [INBOX]\n"
            )
            out_gmail = Path(tmpdir) / "gmail.yaml"
            out_outlook = Path(tmpdir) / "outlook.yaml"

            result = DeriveFiltersProcessor().process(
                DeriveFiltersRequest(
                    in_path=str(in_path),
                    out_gmail=str(out_gmail),
                    out_outlook=str(out_outlook),
                    outlook_archive_on_remove_inbox=True,
                )
            )
            self.assertTrue(result.ok())

            import yaml

            action = yaml.safe_load(out_outlook.read_text())["filters"][0]["action"]
            self.assertNotIn("keepInInbox", action)
            self.assertTrue(action.get("noMoveToFolder"))
            # No Archive destination: the marker suppressed it.
            self.assertNotIn("moveToFolder", action)
            # `add` survives because the archive branch never rewrote this spec.
            self.assertEqual(["Tech/Grafana"], action["add"])

    def test_derive_filters_keep_in_inbox_honoured_without_a_category(self):
        """An archive-only rule — `remove: [INBOX]` + `keepInInbox`, no `add`.

        Regression: `normalize_filter_for_outlook` carries `keepInInbox` only
        when add/forward/moveToFolder has content, so this form normalizes to
        `action: {}` and the marker is gone by the time the archive branch runs.
        A spec-only check therefore missed it and archived the rule — exactly
        what the directive forbids. The marker is now read from either the
        source or the normalized spec, and the source always has it.

        The pairing is meaningful rather than malformed: under
        `--outlook-archive-on-remove-inbox` it is `remove: [INBOX]` itself that
        produces the moveToFolder there is to suppress.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = Path(tmpdir) / "filters.yaml"
            in_path.write_text(
                "filters:\n"
                "  - match:\n"
                "      from: grafana.com\n"
                "    action:\n"
                "      keepInInbox: true\n"
                "      remove: [INBOX]\n"
            )
            out_gmail = Path(tmpdir) / "gmail.yaml"
            out_outlook = Path(tmpdir) / "outlook.yaml"

            result = DeriveFiltersProcessor().process(
                DeriveFiltersRequest(
                    in_path=str(in_path),
                    out_gmail=str(out_gmail),
                    out_outlook=str(out_outlook),
                    outlook_archive_on_remove_inbox=True,
                )
            )
            self.assertTrue(result.ok())

            import yaml

            # No Archive destination is derived. With no other action to keep,
            # the rule is omitted entirely rather than emitted with an empty
            # action — see
            # test_derive_filters_omits_an_actionless_archive_only_rule for why
            # an actionless spec must not reach sync. Asserting on the whole
            # list keeps this test honest about that outcome instead of indexing
            # a spec that is correctly no longer there.
            outlook = yaml.safe_load(out_outlook.read_text())["filters"]
            self.assertEqual([], outlook)

    def test_derive_filters_omits_an_actionless_archive_only_rule(self):
        """Suppressing the only action must omit the rule, not emit an empty one.

        Regression: an archive-only `keepInInbox` rule has its Archive move
        suppressed and nothing else to keep, leaving `action: {}`. The spec still
        carried criteria, so `OutlookRulesSyncProcessor` treated it as a rule and
        called `create_filter(criteria, {})` — and `create_filter` sets
        `stopProcessingRules: True` unconditionally
        (`core/outlook/_mail_labels.py:202`). That is a rule which matches mail,
        does nothing, and halts every later inbox rule.

        Omitting it is what the directive asks for: the mail stays in the inbox
        untouched, identical to having no rule at all.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = Path(tmpdir) / "filters.yaml"
            in_path.write_text(
                "filters:\n"
                "  - match:\n"
                "      from: grafana.com\n"
                "    action:\n"
                "      keepInInbox: true\n"
                "      remove: [INBOX]\n"
                "  - match:\n"
                "      from: shop.example.com\n"
                "    action:\n"
                "      add: [Lists/Commercial]\n"
                "      remove: [INBOX]\n"
            )
            out_gmail = Path(tmpdir) / "gmail.yaml"
            out_outlook = Path(tmpdir) / "outlook.yaml"

            result = DeriveFiltersProcessor().process(
                DeriveFiltersRequest(
                    in_path=str(in_path),
                    out_gmail=str(out_gmail),
                    out_outlook=str(out_outlook),
                    outlook_archive_on_remove_inbox=True,
                )
            )
            self.assertTrue(result.ok())

            import yaml

            outlook = yaml.safe_load(out_outlook.read_text())["filters"]
            senders = [f["match"]["from"] for f in outlook]
            self.assertNotIn("grafana.com", senders, "actionless rule must be omitted")
            # The rule that still has an action survives — this is a targeted
            # drop, not "keepInInbox removes rules".
            self.assertIn("shop.example.com", senders)
            self.assertEqual(1, len(outlook))

            # Gmail is a pass-through, so the source rule is untouched there and
            # its `remove: [INBOX]` is still honoured.
            gmail = yaml.safe_load(out_gmail.read_text())["filters"]
            self.assertEqual(2, len(gmail))

    def test_derive_filters_omits_a_spec_whose_add_coerced_to_empty(self):
        """`add: ["", null]` is actionless too, and must be dropped.

        Regression: `_drop_actionless_specs` tested the action dict's
        truthiness. `_coerce_label_list` turns `["", null]` into `[]`, so the
        action is `{"add": []}` — truthy as a dict while carrying nothing. It
        survived the drop, and sync's own re-normalization then discarded the
        empty list, leaving `{}` and creating exactly the stop-processing no-op
        rule the drop exists to prevent.

        The check now tests the meaningful values. The keepInInbox /
        noMoveToFolder markers are excluded from that set on purpose: they
        modify an action rather than being one.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = Path(tmpdir) / "filters.yaml"
            in_path.write_text(
                "filters:\n"
                "  - match:\n"
                "      from: grafana.com\n"
                "    action:\n"
                '      add: ["", null]\n'
                "      keepInInbox: true\n"
                "      remove: [INBOX]\n"
                "  - match:\n"
                "      from: shop.example.com\n"
                "    action:\n"
                "      add: [Lists/Commercial]\n"
                "      remove: [INBOX]\n"
            )
            out_gmail = Path(tmpdir) / "gmail.yaml"
            out_outlook = Path(tmpdir) / "outlook.yaml"

            result = DeriveFiltersProcessor().process(
                DeriveFiltersRequest(
                    in_path=str(in_path),
                    out_gmail=str(out_gmail),
                    out_outlook=str(out_outlook),
                    outlook_archive_on_remove_inbox=True,
                )
            )
            self.assertTrue(result.ok())

            import yaml

            outlook = yaml.safe_load(out_outlook.read_text())["filters"]
            senders = [f["match"]["from"] for f in outlook]
            self.assertNotIn("grafana.com", senders, "empty add is still actionless")
            # The real rule beside it survives: this is a targeted drop.
            self.assertEqual(["shop.example.com"], senders)

    def test_derive_filters_keep_in_inbox_survives_a_dropped_entry(self):
        """A dropped entry ahead of a marked rule must not misalign the lookup.

        Regression: `_apply_archive_on_remove_inbox` read `filters[i]`, but
        `normalize_filters_for_outlook` drops entries that normalize to None, so
        `out_specs` is not positionally aligned with `filters`. With a dropped
        entry first, the guard inspected the *wrong* source rule, missed the
        marker, and archived the marked rule anyway.

        Verified before the fix: a leading non-dict entry gives len(filters)=2,
        len(out_specs)=1, and filters[0] is the malformed entry rather than the
        rule that survived normalization.

        The second rule is here on purpose: it proves the pairing stays exact
        past the drop instead of merely being off-by-one in a harmless way.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = Path(tmpdir) / "filters.yaml"
            in_path.write_text(
                "filters:\n"
                # Dropped by normalization: no criteria and no action.
                "  - match: {}\n"
                "    action: {}\n"
                "  - match:\n"
                "      from: grafana.com\n"
                "    action:\n"
                "      add: [Tech/Grafana]\n"
                "      keepInInbox: true\n"
                "      remove: [INBOX]\n"
                "  - match:\n"
                "      from: shop.example.com\n"
                "    action:\n"
                "      add: [Lists/Commercial]\n"
                "      remove: [INBOX]\n"
            )
            out_gmail = Path(tmpdir) / "gmail.yaml"
            out_outlook = Path(tmpdir) / "outlook.yaml"

            result = DeriveFiltersProcessor().process(
                DeriveFiltersRequest(
                    in_path=str(in_path),
                    out_gmail=str(out_gmail),
                    out_outlook=str(out_outlook),
                    outlook_archive_on_remove_inbox=True,
                )
            )
            self.assertTrue(result.ok())

            import yaml

            derived = yaml.safe_load(out_outlook.read_text())["filters"]
            self.assertEqual(2, len(derived), "the malformed entry should be dropped")

            by_sender = {f["match"]["from"]: f["action"] for f in derived}

            # The marked rule kept its label and was NOT archived.
            grafana = by_sender["grafana.com"]
            self.assertTrue(grafana.get("noMoveToFolder"))
            self.assertNotIn("moveToFolder", grafana)
            self.assertEqual(["Tech/Grafana"], grafana["add"])

            # The unmarked rule after it still archives — pairing stayed exact.
            commercial = by_sender["shop.example.com"]
            self.assertEqual("Archive", commercial.get("moveToFolder"))
            self.assertNotIn("add", commercial)

    def test_derive_filters_archive_on_remove_inbox_still_archives_unmarked(self):
        """Contrast: without the marker, remove:[INBOX] must still derive Archive.

        Guards the fix above from becoming "keepInInbox disables archiving for
        everyone", which would stop commercial and newsletter mail being filed.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = Path(tmpdir) / "filters.yaml"
            in_path.write_text(
                "filters:\n"
                "  - match:\n"
                "      from: shop.example.com\n"
                "    action:\n"
                "      add: [Lists/Commercial]\n"
                "      remove: [INBOX]\n"
            )
            out_gmail = Path(tmpdir) / "gmail.yaml"
            out_outlook = Path(tmpdir) / "outlook.yaml"

            result = DeriveFiltersProcessor().process(
                DeriveFiltersRequest(
                    in_path=str(in_path),
                    out_gmail=str(out_gmail),
                    out_outlook=str(out_outlook),
                    outlook_archive_on_remove_inbox=True,
                )
            )
            self.assertTrue(result.ok())

            import yaml

            action = yaml.safe_load(out_outlook.read_text())["filters"][0]["action"]
            self.assertEqual("Archive", action.get("moveToFolder"))
            self.assertNotIn("add", action)
            self.assertNotIn("noMoveToFolder", action)

    def test_derive_filters_keep_in_inbox_stripped_with_all_flags_off(self):
        """Both flags off means neither branch runs — the marker must still be converted.

        Regression: stripping used to live inside the move/archive branches, which
        are mutually exclusive and both skipped under --no-outlook-move-to-folders,
        so keepInInbox leaked into the derived Outlook config.

        Now the conversion (_strip_keep_in_inbox) happens unconditionally and
        produces noMoveToFolder: true so the plan/sweep stage can honour it
        regardless of which flags were active at derive time.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = Path(tmpdir) / "filters.yaml"
            in_path.write_text(
                "filters:\n"
                "  - match:\n"
                "      from: grafana.com\n"
                "    action:\n"
                "      add: [Tech/Grafana]\n"
                "      keepInInbox: true\n"
            )
            out_gmail = Path(tmpdir) / "gmail.yaml"
            out_outlook = Path(tmpdir) / "outlook.yaml"

            result = DeriveFiltersProcessor().process(
                DeriveFiltersRequest(
                    in_path=str(in_path),
                    out_gmail=str(out_gmail),
                    out_outlook=str(out_outlook),
                    outlook_archive_on_remove_inbox=False,
                    outlook_move_to_folders=False,
                )
            )
            self.assertTrue(result.ok())

            import yaml

            action = yaml.safe_load(out_outlook.read_text())["filters"][0]["action"]
            self.assertNotIn("keepInInbox", action)
            # No folder move was requested, so none should have been derived.
            self.assertNotIn("moveToFolder", action)
            self.assertEqual(["Tech/Grafana"], action["add"])
            # The internal marker is present so later stages can honour keepInInbox.
            self.assertTrue(action.get("noMoveToFolder"))

    def test_derive_filters_processor_empty_filters(self):
        """DeriveFiltersProcessor handles empty filters list."""
        with tempfile.TemporaryDirectory() as tmpdir:
            in_path = Path(tmpdir) / "empty.yaml"
            in_path.write_text("filters: []\n")

            out_gmail = Path(tmpdir) / "g.yaml"
            out_outlook = Path(tmpdir) / "o.yaml"

            request = DeriveFiltersRequest(
                in_path=str(in_path),
                out_gmail=str(out_gmail),
                out_outlook=str(out_outlook),
            )
            result = DeriveFiltersProcessor().process(request)

            self.assertTrue(result.ok())
            self.assertEqual(0, result.payload.filters_count)

    def test_derive_filters_producer_output(self):
        """DeriveFiltersProducer prints paths."""
        result = ResultEnvelope(
            status="success",
            payload=DeriveFiltersResult(
                gmail_path=test_path("gmail.yaml"),
                outlook_path=test_path("outlook.yaml"),
                filters_count=10,
            ),
        )
        buf = io.StringIO()
        with redirect_stdout(buf):
            DeriveFiltersProducer().produce(result)
        output = buf.getvalue()
        self.assertIn("gmail:", output)
        self.assertIn("outlook:", output)
