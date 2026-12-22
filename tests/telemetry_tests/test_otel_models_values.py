"""Tests for telemetry/otel/models.py OTLP dataclasses: OTLPValue,
OTLPAttribute and OTLPResource."""

import unittest

from telemetry.otel.models import OTLPAttribute, OTLPResource, OTLPValue
from tests.telemetry_tests.otel_models_helpers import _attr_dict, _resource_dict


def _full_resource_dict() -> dict:
    return _resource_dict(
        _attr_dict("service.name", stringValue="my-service"),
        _attr_dict("service.version", stringValue="1.2.3"),
        _attr_dict("host.arch", stringValue="arm64"),
        _attr_dict("os.type", stringValue="darwin"),
        _attr_dict("os.version", stringValue="24.0.0"),
    )


# ---------------------------------------------------------------------------
# OTLPValue
# ---------------------------------------------------------------------------


class TestOTLPValueAsStr(unittest.TestCase):
    def test_string_value(self):
        v = OTLPValue(string_value="hello")
        self.assertEqual(v.as_str(), "hello")

    def test_int_value(self):
        v = OTLPValue(int_value=42)
        self.assertEqual(v.as_str(), "42")

    def test_double_value(self):
        v = OTLPValue(double_value=3.14)
        self.assertEqual(v.as_str(), "3.14")

    def test_bool_value_true(self):
        v = OTLPValue(bool_value=True)
        self.assertEqual(v.as_str(), "True")

    def test_bool_value_false(self):
        v = OTLPValue(bool_value=False)
        self.assertEqual(v.as_str(), "False")

    def test_all_none_returns_empty_string(self):
        v = OTLPValue()
        self.assertEqual(v.as_str(), "")

    def test_string_takes_priority_over_int(self):
        # string_value is checked first
        v = OTLPValue(string_value="hi", int_value=99)
        self.assertEqual(v.as_str(), "hi")


class TestOTLPValueAsFloat(unittest.TestCase):
    def test_double_value(self):
        v = OTLPValue(double_value=2.5)
        self.assertAlmostEqual(v.as_float(), 2.5)

    def test_int_value(self):
        v = OTLPValue(int_value=10)
        self.assertAlmostEqual(v.as_float(), 10.0)

    def test_numeric_string_value(self):
        v = OTLPValue(string_value="3.14")
        self.assertAlmostEqual(v.as_float(), 3.14)

    def test_non_numeric_string_returns_zero(self):
        """The except (ValueError, TypeError) fallback must return 0.0."""
        v = OTLPValue(string_value="not-a-number")
        self.assertAlmostEqual(v.as_float(), 0.0)

    def test_bool_value_true(self):
        v = OTLPValue(bool_value=True)
        self.assertAlmostEqual(v.as_float(), 1.0)

    def test_bool_value_false(self):
        # True->1.0 and False->0.0 together confirm the bool branch is exercised
        # (False->0.0 alone could pass even if the bool branch were absent, since 0.0 is also the default)
        v = OTLPValue(bool_value=False)
        self.assertAlmostEqual(v.as_float(), 0.0)
        self.assertAlmostEqual(OTLPValue(bool_value=True).as_float(), 1.0)

    def test_all_none_returns_zero(self):
        v = OTLPValue()
        self.assertAlmostEqual(v.as_float(), 0.0)

    def test_double_takes_priority_over_int(self):
        v = OTLPValue(double_value=1.5, int_value=99)
        self.assertAlmostEqual(v.as_float(), 1.5)


class TestOTLPValueFromDict(unittest.TestCase):
    def test_string_value(self):
        v = OTLPValue.from_dict({"stringValue": "foo"})
        self.assertEqual(v.string_value, "foo")
        self.assertIsNone(v.int_value)
        self.assertIsNone(v.double_value)
        self.assertIsNone(v.bool_value)

    def test_int_value(self):
        v = OTLPValue.from_dict({"intValue": 7})
        self.assertEqual(v.int_value, 7)

    def test_double_value(self):
        v = OTLPValue.from_dict({"doubleValue": 1.23})
        self.assertAlmostEqual(v.double_value, 1.23)

    def test_bool_value(self):
        v = OTLPValue.from_dict({"boolValue": True})
        self.assertTrue(v.bool_value)

    def test_empty_dict_gives_all_none(self):
        v = OTLPValue.from_dict({})
        self.assertIsNone(v.string_value)
        self.assertIsNone(v.int_value)
        self.assertIsNone(v.double_value)
        self.assertIsNone(v.bool_value)


# ---------------------------------------------------------------------------
# OTLPAttribute
# ---------------------------------------------------------------------------


class TestOTLPAttributeFromDict(unittest.TestCase):
    def test_key_and_string_value(self):
        a = OTLPAttribute.from_dict({"key": "my.key", "value": {"stringValue": "bar"}})
        self.assertEqual(a.key, "my.key")
        self.assertEqual(a.value.string_value, "bar")

    def test_missing_key_defaults_to_empty(self):
        a = OTLPAttribute.from_dict({"value": {"intValue": 5}})
        self.assertEqual(a.key, "")
        self.assertEqual(a.value.int_value, 5)

    def test_missing_value_gives_empty_otlp_value(self):
        a = OTLPAttribute.from_dict({"key": "k"})
        self.assertIsNone(a.value.string_value)
        self.assertIsNone(a.value.int_value)


# ---------------------------------------------------------------------------
# OTLPResource
# ---------------------------------------------------------------------------


class TestOTLPResourceFromDict(unittest.TestCase):
    def test_all_known_attributes_extracted(self):
        r = OTLPResource.from_dict(_full_resource_dict())
        self.assertEqual(r.service_name, "my-service")
        self.assertEqual(r.service_version, "1.2.3")
        self.assertEqual(r.host_arch, "arm64")
        self.assertEqual(r.os_type, "darwin")
        self.assertEqual(r.os_version, "24.0.0")

    def test_missing_optional_attributes_are_none(self):
        r = OTLPResource.from_dict(_resource_dict(_attr_dict("service.name", stringValue="svc")))
        self.assertEqual(r.service_name, "svc")
        self.assertIsNone(r.host_arch)
        self.assertIsNone(r.os_type)
        self.assertIsNone(r.os_version)

    def test_empty_attributes_list(self):
        r = OTLPResource.from_dict({"attributes": []})
        self.assertEqual(r.service_name, "")
        self.assertEqual(r.service_version, "")

    def test_missing_attributes_key(self):
        r = OTLPResource.from_dict({})
        self.assertEqual(r.service_name, "")

    def test_raw_attributes_preserved(self):
        r = OTLPResource.from_dict(_full_resource_dict())
        self.assertEqual(len(r.raw_attributes), 5)


class TestOTLPResourceGetAttr(unittest.TestCase):
    def setUp(self):
        self.resource = OTLPResource.from_dict(
            _resource_dict(_attr_dict("service.name", stringValue="test-svc"))
        )

    def test_get_attr_found(self):
        self.assertEqual(self.resource.get_attr("service.name"), "test-svc")

    def test_get_attr_not_found(self):
        self.assertIsNone(self.resource.get_attr("nonexistent.key"))


if __name__ == "__main__":
    unittest.main()
