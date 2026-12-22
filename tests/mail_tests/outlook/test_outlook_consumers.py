"""Tests for mail/outlook/consumers.py."""

import unittest
from unittest.mock import Mock

from mail.outlook.consumers import (
    OutlookCalendarAddConsumer,
    OutlookCalendarAddFromConfigConsumer,
    OutlookCalendarAddPayload,
    OutlookCalendarAddRecurringConsumer,
    OutlookCalendarAddRecurringPayload,
    OutlookCategoriesExportConsumer,
    OutlookCategoriesExportPayload,
    OutlookCategoriesListConsumer,
    OutlookCategoriesListPayload,
    OutlookCategoriesSyncConsumer,
    OutlookFoldersSyncConsumer,
    OutlookFoldersSyncPayload,
    OutlookRulesDeleteConsumer,
    OutlookRulesExportConsumer,
    OutlookRulesExportPayload,
    OutlookRulesListConsumer,
    # Payload dataclasses
    OutlookRulesListPayload,
    OutlookRulesSweepConsumer,
    OutlookRulesSweepPayload,
    OutlookRulesSyncConsumer,
    OutlookRulesSyncPayload,
    _BaseCachedExportConsumer,
    _BaseCachedListConsumer,
    _BaseSyncConsumer,
)
from tests.fixtures import test_path

# =============================================================================
# Payload Dataclass Tests
# =============================================================================


class TestOutlookRulesListPayload(unittest.TestCase):
    """Tests for OutlookRulesListPayload."""

    def test_default_values(self):
        client = Mock()
        payload = OutlookRulesListPayload(client=client)
        self.assertEqual(payload.client, client)
        self.assertFalse(payload.use_cache)
        self.assertEqual(payload.cache_ttl, 600)

    def test_custom_values(self):
        client = Mock()
        payload = OutlookRulesListPayload(client=client, use_cache=True, cache_ttl=300)
        self.assertTrue(payload.use_cache)
        self.assertEqual(payload.cache_ttl, 300)

    def test_missing_client_raises_type_error(self):
        """client is a required field with no default; omitting it must raise TypeError."""
        with self.assertRaisesRegex(TypeError, "client"):
            OutlookRulesListPayload()


class TestOutlookRulesExportPayload(unittest.TestCase):
    """Tests for OutlookRulesExportPayload."""

    def test_required_fields(self):
        client = Mock()
        payload = OutlookRulesExportPayload(client=client, out_path=test_path("rules.yaml"))
        self.assertEqual(payload.out_path, test_path("rules.yaml"))

    def test_default_cache_values(self):
        client = Mock()
        payload = OutlookRulesExportPayload(client=client, out_path=test_path("out.yaml"))
        self.assertFalse(payload.use_cache)
        self.assertEqual(payload.cache_ttl, 600)

    def test_missing_out_path_raises_type_error(self):
        """out_path is required with no default; omitting it must raise TypeError."""
        client = Mock()
        with self.assertRaisesRegex(TypeError, "out_path"):
            OutlookRulesExportPayload(client=client)

    def test_missing_client_raises_type_error(self):
        """client is required with no default; omitting it must raise TypeError."""
        with self.assertRaisesRegex(TypeError, "client"):
            OutlookRulesExportPayload(out_path=test_path("out.yaml"))


class TestOutlookRulesSyncPayload(unittest.TestCase):
    """Tests for OutlookRulesSyncPayload."""

    def test_default_values(self):
        client = Mock()
        payload = OutlookRulesSyncPayload(client=client, config_path="/cfg.yaml")
        self.assertFalse(payload.dry_run)
        self.assertFalse(payload.delete_missing)
        self.assertFalse(payload.move_to_folders)
        self.assertFalse(payload.verbose)

    def test_all_flags(self):
        client = Mock()
        payload = OutlookRulesSyncPayload(
            client=client,
            config_path="/cfg.yaml",
            dry_run=True,
            delete_missing=True,
            move_to_folders=True,
            verbose=True,
        )
        self.assertTrue(payload.dry_run)
        self.assertTrue(payload.delete_missing)
        self.assertTrue(payload.move_to_folders)
        self.assertTrue(payload.verbose)

    def test_missing_config_path_raises_type_error(self):
        """config_path is required with no default; omitting it must raise TypeError."""
        client = Mock()
        with self.assertRaisesRegex(TypeError, "config_path"):
            OutlookRulesSyncPayload(client=client)

    def test_missing_client_raises_type_error(self):
        """client is required with no default; omitting it must raise TypeError."""
        with self.assertRaisesRegex(TypeError, "client"):
            OutlookRulesSyncPayload(config_path="/cfg.yaml")


class TestOutlookRulesSweepPayload(unittest.TestCase):
    """Tests for OutlookRulesSweepPayload."""

    def test_default_values(self):
        client = Mock()
        payload = OutlookRulesSweepPayload(client=client, config_path="/cfg.yaml")
        self.assertEqual(payload.days, 30)
        self.assertEqual(payload.top, 25)
        self.assertEqual(payload.pages, 2)
        self.assertFalse(payload.clear_cache)

    def test_custom_pagination(self):
        client = Mock()
        payload = OutlookRulesSweepPayload(
            client=client,
            config_path="/cfg.yaml",
            days=7,
            top=50,
            pages=5,
        )
        self.assertEqual(payload.days, 7)
        self.assertEqual(payload.top, 50)
        self.assertEqual(payload.pages, 5)


class TestOutlookCalendarAddPayload(unittest.TestCase):
    """Tests for OutlookCalendarAddPayload."""

    def test_required_fields(self):
        client = Mock()
        payload = OutlookCalendarAddPayload(
            client=client,
            subject="Meeting",
            start_iso="2024-01-15T10:00:00",
            end_iso="2024-01-15T11:00:00",
        )
        self.assertEqual(payload.subject, "Meeting")
        self.assertEqual(payload.start_iso, "2024-01-15T10:00:00")

    def test_optional_fields_defaults(self):
        client = Mock()
        payload = OutlookCalendarAddPayload(
            client=client,
            subject="Test",
            start_iso="2024-01-01",
            end_iso="2024-01-02",
        )
        self.assertIsNone(payload.calendar_name)
        self.assertIsNone(payload.tz)
        self.assertIsNone(payload.body_html)
        self.assertFalse(payload.all_day)
        self.assertIsNone(payload.location)
        self.assertFalse(payload.no_reminder)


class TestOutlookCalendarAddRecurringPayload(unittest.TestCase):
    """Tests for OutlookCalendarAddRecurringPayload."""

    def test_required_fields(self):
        client = Mock()
        payload = OutlookCalendarAddRecurringPayload(
            client=client,
            subject="Standup",
            start_time="09:00",
            end_time="09:30",
            repeat="weekly",
            range_start="2024-01-01",
        )
        self.assertEqual(payload.subject, "Standup")
        self.assertEqual(payload.repeat, "weekly")

    def test_optional_recurrence_fields(self):
        client = Mock()
        payload = OutlookCalendarAddRecurringPayload(
            client=client,
            subject="Test",
            start_time="10:00",
            end_time="11:00",
            repeat="daily",
            range_start="2024-01-01",
            interval=2,
            byday=["MO", "WE", "FR"],
            until="2024-12-31",
            count=52,
            exdates=["2024-07-04"],
        )
        self.assertEqual(payload.interval, 2)
        self.assertEqual(payload.byday, ["MO", "WE", "FR"])
        self.assertEqual(payload.until, "2024-12-31")
        self.assertEqual(payload.count, 52)
        self.assertEqual(payload.exdates, ["2024-07-04"])


# =============================================================================
# Base Consumer Class Tests
# =============================================================================


class TestBaseCachedListConsumer(unittest.TestCase):
    """Tests for _BaseCachedListConsumer base class."""

    def test_initialization_with_defaults(self):
        """Test initialization with default cache parameters."""
        client = Mock()
        consumer = _BaseCachedListConsumer(client=client)
        self.assertEqual(consumer._client, client)
        self.assertFalse(consumer._use_cache)
        self.assertEqual(consumer._cache_ttl, 600)

    def test_initialization_with_custom_values(self):
        """Test initialization with custom cache parameters."""
        client = Mock()
        consumer = _BaseCachedListConsumer(client=client, use_cache=True, cache_ttl=300)
        self.assertEqual(consumer._client, client)
        self.assertTrue(consumer._use_cache)
        self.assertEqual(consumer._cache_ttl, 300)

    def test_inheritance_by_rules_list_consumer(self):
        """Test that OutlookRulesListConsumer inherits from base."""
        self.assertTrue(issubclass(OutlookRulesListConsumer, _BaseCachedListConsumer))

    def test_inheritance_by_categories_list_consumer(self):
        """Test that OutlookCategoriesListConsumer inherits from base."""
        self.assertTrue(issubclass(OutlookCategoriesListConsumer, _BaseCachedListConsumer))


class TestBaseCachedExportConsumer(unittest.TestCase):
    """Tests for _BaseCachedExportConsumer base class."""

    def test_initialization_with_defaults(self):
        """Test initialization with default cache parameters."""
        client = Mock()
        consumer = _BaseCachedExportConsumer(client=client, out_path="/test/out.yaml")
        self.assertEqual(consumer._client, client)
        self.assertEqual(consumer._out_path, "/test/out.yaml")
        self.assertFalse(consumer._use_cache)
        self.assertEqual(consumer._cache_ttl, 600)

    def test_initialization_with_custom_values(self):
        """Test initialization with custom cache parameters."""
        client = Mock()
        consumer = _BaseCachedExportConsumer(
            client=client, out_path="/custom/path.yaml", use_cache=True, cache_ttl=120
        )
        self.assertEqual(consumer._out_path, "/custom/path.yaml")
        self.assertTrue(consumer._use_cache)
        self.assertEqual(consumer._cache_ttl, 120)

    def test_inheritance_by_rules_export_consumer(self):
        """Test that OutlookRulesExportConsumer inherits from base."""
        self.assertTrue(issubclass(OutlookRulesExportConsumer, _BaseCachedExportConsumer))

    def test_inheritance_by_categories_export_consumer(self):
        """Test that OutlookCategoriesExportConsumer inherits from base."""
        self.assertTrue(issubclass(OutlookCategoriesExportConsumer, _BaseCachedExportConsumer))


class TestBaseSyncConsumer(unittest.TestCase):
    """Tests for _BaseSyncConsumer base class."""

    def test_initialization_with_defaults(self):
        """Test initialization with default dry_run parameter."""
        client = Mock()
        consumer = _BaseSyncConsumer(client=client, config_path="/config.yaml")
        self.assertEqual(consumer._client, client)
        self.assertEqual(consumer._config_path, "/config.yaml")
        self.assertFalse(consumer._dry_run)

    def test_initialization_with_dry_run(self):
        """Test initialization with dry_run enabled."""
        client = Mock()
        consumer = _BaseSyncConsumer(client=client, config_path="/cfg.yaml", dry_run=True)
        self.assertEqual(consumer._config_path, "/cfg.yaml")
        self.assertTrue(consumer._dry_run)

    def test_inheritance_by_categories_sync_consumer(self):
        """Test that OutlookCategoriesSyncConsumer inherits from base."""
        self.assertTrue(issubclass(OutlookCategoriesSyncConsumer, _BaseSyncConsumer))

    def test_inheritance_by_folders_sync_consumer(self):
        """Test that OutlookFoldersSyncConsumer inherits from base."""
        self.assertTrue(issubclass(OutlookFoldersSyncConsumer, _BaseSyncConsumer))


# =============================================================================
# Consumer Class Tests
# =============================================================================


class TestOutlookRulesListConsumer(unittest.TestCase):
    """Tests for OutlookRulesListConsumer."""

    def test_consume_creates_payload(self):
        client = Mock()
        consumer = OutlookRulesListConsumer(client=client)
        payload = consumer.consume()
        self.assertIsInstance(payload, OutlookRulesListPayload)
        self.assertEqual(payload.client, client)

    def test_consume_with_cache(self):
        client = Mock()
        consumer = OutlookRulesListConsumer(client=client, use_cache=True, cache_ttl=120)
        payload = consumer.consume()
        self.assertTrue(payload.use_cache)
        self.assertEqual(payload.cache_ttl, 120)

    def test_init_missing_client_raises_type_error(self):
        """client is a required positional/keyword arg with no default."""
        with self.assertRaisesRegex(TypeError, "client"):
            OutlookRulesListConsumer()


class TestOutlookRulesExportConsumer(unittest.TestCase):
    """Tests for OutlookRulesExportConsumer."""

    def test_consume_creates_payload(self):
        client = Mock()
        consumer = OutlookRulesExportConsumer(client=client, out_path="/out.yaml")
        payload = consumer.consume()
        self.assertEqual(payload.out_path, "/out.yaml")


class TestOutlookRulesSyncConsumer(unittest.TestCase):
    """Tests for OutlookRulesSyncConsumer."""

    def test_consume_with_all_flags(self):
        client = Mock()
        consumer = OutlookRulesSyncConsumer(
            client=client,
            config_path="/config.yaml",
            dry_run=True,
            delete_missing=True,
            move_to_folders=True,
            verbose=True,
        )
        payload = consumer.consume()
        self.assertEqual(payload.config_path, "/config.yaml")
        self.assertTrue(payload.dry_run)
        self.assertTrue(payload.delete_missing)


class TestOutlookRulesDeleteConsumer(unittest.TestCase):
    """Tests for OutlookRulesDeleteConsumer."""

    def test_consume_creates_payload(self):
        client = Mock()
        consumer = OutlookRulesDeleteConsumer(client=client, rule_id="rule-123")
        payload = consumer.consume()
        self.assertEqual(payload.rule_id, "rule-123")


class TestOutlookRulesSweepConsumer(unittest.TestCase):
    """Tests for OutlookRulesSweepConsumer."""

    def test_consume_with_custom_params(self):
        client = Mock()
        consumer = OutlookRulesSweepConsumer(
            client=client,
            config_path="/cfg.yaml",
            days=14,
            top=100,
            pages=10,
            clear_cache=True,
        )
        payload = consumer.consume()
        self.assertEqual(payload.days, 14)
        self.assertEqual(payload.top, 100)
        self.assertTrue(payload.clear_cache)


class TestOutlookCategoriesListConsumer(unittest.TestCase):
    """Tests for OutlookCategoriesListConsumer."""

    def test_consume_creates_payload(self):
        client = Mock()
        consumer = OutlookCategoriesListConsumer(client=client)
        payload = consumer.consume()
        self.assertIsInstance(payload, OutlookCategoriesListPayload)

    def test_inherits_cache_parameters_from_base(self):
        """Test that cache parameters are inherited from base class."""
        client = Mock()
        consumer = OutlookCategoriesListConsumer(client=client, use_cache=True, cache_ttl=180)
        payload = consumer.consume()
        self.assertTrue(payload.use_cache)
        self.assertEqual(payload.cache_ttl, 180)

    def test_init_missing_client_raises_type_error(self):
        """client is a required positional/keyword arg with no default."""
        with self.assertRaisesRegex(TypeError, "client"):
            OutlookCategoriesListConsumer()


class TestOutlookCategoriesExportConsumer(unittest.TestCase):
    """Tests for OutlookCategoriesExportConsumer."""

    def test_consume_creates_payload(self):
        """Test that consume creates correct payload."""
        client = Mock()
        consumer = OutlookCategoriesExportConsumer(client=client, out_path="/test.yaml")
        payload = consumer.consume()
        self.assertIsInstance(payload, OutlookCategoriesExportPayload)
        self.assertEqual(payload.out_path, "/test.yaml")

    def test_inherits_from_base_export_consumer(self):
        """Test that it inherits cache and path from base class."""
        client = Mock()
        consumer = OutlookCategoriesExportConsumer(
            client=client, out_path="/export.yaml", use_cache=True, cache_ttl=240
        )
        payload = consumer.consume()
        self.assertEqual(payload.out_path, "/export.yaml")
        self.assertTrue(payload.use_cache)
        self.assertEqual(payload.cache_ttl, 240)

    def test_init_missing_out_path_raises_type_error(self):
        """out_path is a required positional/keyword arg with no default."""
        client = Mock()
        with self.assertRaisesRegex(TypeError, "out_path"):
            OutlookCategoriesExportConsumer(client=client)


class TestOutlookCategoriesSyncConsumer(unittest.TestCase):
    """Tests for OutlookCategoriesSyncConsumer."""

    def test_consume_with_dry_run(self):
        client = Mock()
        consumer = OutlookCategoriesSyncConsumer(
            client=client, config_path="/labels.yaml", dry_run=True
        )
        payload = consumer.consume()
        self.assertTrue(payload.dry_run)


class TestOutlookFoldersSyncConsumer(unittest.TestCase):
    """Tests for OutlookFoldersSyncConsumer."""

    def test_consume_creates_payload(self):
        client = Mock()
        consumer = OutlookFoldersSyncConsumer(client=client, config_path="/labels.yaml")
        payload = consumer.consume()
        self.assertIsInstance(payload, OutlookFoldersSyncPayload)


class TestOutlookCalendarAddConsumer(unittest.TestCase):
    """Tests for OutlookCalendarAddConsumer."""

    def test_consume_creates_payload(self):
        client = Mock()
        consumer = OutlookCalendarAddConsumer(
            client=client,
            subject="Meeting",
            start_iso="2024-01-15T10:00:00",
            end_iso="2024-01-15T11:00:00",
            calendar_name="Work",
            location="Room 101",
        )
        payload = consumer.consume()
        self.assertEqual(payload.subject, "Meeting")
        self.assertEqual(payload.calendar_name, "Work")
        self.assertEqual(payload.location, "Room 101")


class TestOutlookCalendarAddRecurringConsumer(unittest.TestCase):
    """Tests for OutlookCalendarAddRecurringConsumer."""

    def test_consume_creates_payload(self):
        client = Mock()
        consumer = OutlookCalendarAddRecurringConsumer(
            client=client,
            subject="Standup",
            start_time="09:00",
            end_time="09:30",
            repeat="weekly",
            range_start="2024-01-01",
            byday=["MO", "TU", "WE", "TH", "FR"],
        )
        payload = consumer.consume()
        self.assertEqual(payload.repeat, "weekly")
        self.assertEqual(payload.byday, ["MO", "TU", "WE", "TH", "FR"])


class TestOutlookCalendarAddFromConfigConsumer(unittest.TestCase):
    """Tests for OutlookCalendarAddFromConfigConsumer."""

    def test_consume_creates_payload(self):
        client = Mock()
        consumer = OutlookCalendarAddFromConfigConsumer(
            client=client, config_path="/events.yaml", no_reminder=True
        )
        payload = consumer.consume()
        self.assertEqual(payload.config_path, "/events.yaml")
        self.assertTrue(payload.no_reminder)


class TestConsumerSadPaths(unittest.TestCase):
    """Missing/unknown argument edges for consumers and their bases."""

    def test_base_list_consumer_missing_client_raises(self):
        with self.assertRaisesRegex(TypeError, "client"):
            _BaseCachedListConsumer()
        self.assertIs(_BaseCachedListConsumer(client="c")._client, "c")

    def test_base_export_consumer_missing_out_path_raises(self):
        with self.assertRaisesRegex(TypeError, "out_path"):
            _BaseCachedExportConsumer(client=Mock())
        self.assertEqual(_BaseCachedExportConsumer(client=Mock(), out_path="/o")._out_path, "/o")

    def test_base_sync_consumer_missing_config_path_raises(self):
        with self.assertRaisesRegex(TypeError, "config_path"):
            _BaseSyncConsumer(client=Mock())
        self.assertEqual(_BaseSyncConsumer(client=Mock(), config_path="/c")._config_path, "/c")

    def test_export_consumer_missing_out_path_raises(self):
        with self.assertRaisesRegex(TypeError, "out_path"):
            OutlookRulesExportConsumer(client=Mock())
        consumer = OutlookRulesExportConsumer(client=Mock(), out_path="/o.yaml")
        self.assertEqual(consumer.consume().out_path, "/o.yaml")

    def test_categories_sync_consumer_missing_config_path_raises(self):
        with self.assertRaisesRegex(TypeError, "config_path"):
            OutlookCategoriesSyncConsumer(client=Mock())

    def test_folders_sync_consumer_missing_config_path_raises(self):
        with self.assertRaisesRegex(TypeError, "config_path"):
            OutlookFoldersSyncConsumer(client=Mock())

    def test_rules_delete_consumer_missing_rule_id_raises(self):
        with self.assertRaisesRegex(TypeError, "rule_id"):
            OutlookRulesDeleteConsumer(client=Mock())
        payload = OutlookRulesDeleteConsumer(client=Mock(), rule_id="r1").consume()
        self.assertEqual(payload.rule_id, "r1")

    def test_rules_sync_consume_missing_config_path_raises(self):
        consumer = OutlookRulesSyncConsumer(client=Mock())
        with self.assertRaisesRegex(TypeError, "config_path"):
            consumer.consume()

    def test_rules_sync_consume_unknown_kwarg_raises(self):
        consumer = OutlookRulesSyncConsumer(client=Mock(), config_path="/c", bogus=1)
        with self.assertRaisesRegex(TypeError, "bogus"):
            consumer.consume()

    def test_rules_sweep_consume_missing_config_path_raises(self):
        consumer = OutlookRulesSweepConsumer(client=Mock())
        with self.assertRaisesRegex(TypeError, "config_path"):
            consumer.consume()

    def test_rules_sweep_consume_unknown_kwarg_raises(self):
        consumer = OutlookRulesSweepConsumer(client=Mock(), config_path="/c", bogus=1)
        with self.assertRaisesRegex(TypeError, "bogus"):
            consumer.consume()

    def test_calendar_add_consume_missing_required_raises(self):
        consumer = OutlookCalendarAddConsumer(client=Mock(), subject="S")
        with self.assertRaisesRegex(TypeError, "start_iso"):
            consumer.consume()

    def test_calendar_add_consume_unknown_kwarg_raises(self):
        consumer = OutlookCalendarAddConsumer(
            client=Mock(), subject="S", start_iso="a", end_iso="b", bogus=1
        )
        with self.assertRaisesRegex(TypeError, "bogus"):
            consumer.consume()

    def test_calendar_add_recurring_consume_missing_required_raises(self):
        consumer = OutlookCalendarAddRecurringConsumer(client=Mock(), subject="S")
        with self.assertRaisesRegex(TypeError, "start_time"):
            consumer.consume()

    def test_calendar_add_recurring_consume_unknown_kwarg_raises(self):
        consumer = OutlookCalendarAddRecurringConsumer(
            client=Mock(),
            subject="S",
            start_time="09:00",
            end_time="10:00",
            repeat="daily",
            range_start="2024-01-01",
            bogus=1,
        )
        with self.assertRaisesRegex(TypeError, "bogus"):
            consumer.consume()

    def test_calendar_add_from_config_missing_config_path_raises(self):
        with self.assertRaisesRegex(TypeError, "config_path"):
            OutlookCalendarAddFromConfigConsumer(client=Mock())


if __name__ == "__main__":
    unittest.main(verbosity=2)
