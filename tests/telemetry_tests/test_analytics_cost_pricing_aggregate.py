"""Tests for cost pricing lookup, request aggregation and totals.

Tests for telemetry/otel/analytics/cost.py — cost analysis engine.
"""

import unittest

from telemetry.otel.analytics.cost import (
    _aggregate_requests_by_key,
    _aggregate_requests_by_session_and_model,
    _calculate_totals,
)
from telemetry.pricing import (
    DEFAULT_PRICING_KEY,
    MODEL_PRICING,
    get_cache_read_multiplier,
    get_model_pricing,
)
from tests.telemetry_tests.analytics_cost_helpers import (
    _make_api_request_dict,
)

# ---------------------------------------------------------------------------
# get_model_pricing
# ---------------------------------------------------------------------------


class TestGetModelPricing(unittest.TestCase):
    def test_exact_match_sonnet_4_6(self):
        result = get_model_pricing("claude-sonnet-4-6")
        self.assertEqual(result, (3.0, 15.0))

    def test_exact_match_opus_4_5(self):
        result = get_model_pricing("claude-opus-4-5")
        self.assertEqual(result, (5.0, 25.0))

    def test_exact_match_haiku_4_5(self):
        result = get_model_pricing("claude-haiku-4-5")
        self.assertEqual(result, (1.0, 5.0))

    def test_exact_match_fable(self):
        result = get_model_pricing("claude-fable-5")
        self.assertEqual(result, (10.0, 50.0))

    def test_exact_match_mythos(self):
        result = get_model_pricing("claude-mythos-5")
        self.assertEqual(result, (10.0, 50.0))

    def test_sonnet_5_substring_takes_priority_over_generic_sonnet(self):
        # A hypothetical unlisted sonnet-5 variant should use introductory pricing
        result = get_model_pricing("us.anthropic.claude-sonnet-5-20260901")
        self.assertEqual(result, MODEL_PRICING["claude-sonnet-5"])
        # Confirm it's NOT the generic sonnet rate
        self.assertNotEqual(result, MODEL_PRICING["claude-sonnet"])

    def test_opus_1m_combo(self):
        result = get_model_pricing("claude-opus-4-6-1m-variant")
        self.assertEqual(result, (5.0, 25.0))

    def test_sonnet_1m_combo(self):
        result = get_model_pricing("some-sonnet-1m-extended-context")
        self.assertEqual(result, (3.0, 15.0))

    def test_mythos_substring(self):
        result = get_model_pricing("anthropic.claude-mythos-5-variant")
        self.assertEqual(result, MODEL_PRICING["claude-mythos-5"])

    def test_fable_substring(self):
        result = get_model_pricing("anthropic.claude-fable-5-beta")
        self.assertEqual(result, MODEL_PRICING["claude-fable-5"])

    def test_generic_opus_substring(self):
        # An unlisted opus variant without "1m" falls back to generic opus pricing
        result = get_model_pricing("claude-opus-99-unlisted")
        self.assertEqual(result, MODEL_PRICING["claude-opus"])

    def test_generic_sonnet_substring(self):
        result = get_model_pricing("claude-sonnet-99-unlisted")
        self.assertEqual(result, MODEL_PRICING["claude-sonnet"])

    def test_generic_haiku_substring(self):
        result = get_model_pricing("claude-haiku-99-unlisted")
        self.assertEqual(result, MODEL_PRICING["claude-haiku"])

    def test_total_fallback_to_default(self):
        result = get_model_pricing("completely-unrecognized-model-xyz")
        self.assertEqual(result, MODEL_PRICING[DEFAULT_PRICING_KEY])

    def test_case_insensitive_matching(self):
        # Mixed-case model name — should not crash and should match sonnet fallback
        result_lower = get_model_pricing("claude-sonnet-99-x")
        result_upper = get_model_pricing("Claude-SONNET-99-X")
        self.assertEqual(result_lower, result_upper)
        self.assertEqual(result_upper, MODEL_PRICING["claude-sonnet"])

    def test_case_insensitive_haiku(self):
        result = get_model_pricing("CLAUDE-HAIKU-UNLISTED")
        self.assertEqual(result, MODEL_PRICING["claude-haiku"])

    def test_exact_match_opus_5_5(self):
        self.assertEqual(get_model_pricing("claude-opus-5-5"), (4.0, 20.0))

    def test_opus_5_5_1m_beats_opus_1m(self):
        # "opus-5-5" check comes before "opus"+"1m", which would price it at $5/$25
        result = get_model_pricing("claude-opus-5-5[1m]")
        self.assertEqual(result, MODEL_PRICING["claude-opus-5-5"])
        self.assertNotEqual(result, MODEL_PRICING["claude-opus-4-7-1m"])

    def test_other_opus_1m_unaffected_by_opus_5_5_rule(self):
        self.assertEqual(
            get_model_pricing("claude-opus-5[1m]"), MODEL_PRICING["claude-opus-4-7-1m"]
        )

    def test_fable_and_mythos_5_1_resolve_to_own_keys(self):
        self.assertEqual(get_model_pricing("claude-fable-5-1"), (10.0, 50.0))
        self.assertEqual(get_cache_read_multiplier("anthropic.claude-fable-5-1-beta"), 0.025)
        self.assertEqual(get_cache_read_multiplier("claude-mythos-5-1"), 0.025)
        self.assertEqual(get_cache_read_multiplier("claude-fable-5"), 0.1)

    def test_cache_read_multiplier_defaults_to_standard(self):
        for model in (
            "claude-sonnet-4-6",
            "claude-opus-5[1m]",
            "completely-unrecognized-model-xyz",
        ):
            with self.subTest(model=model):
                self.assertEqual(get_cache_read_multiplier(model), 0.1)

    def test_sonnet_5_beats_sonnet_1m(self):
        # "sonnet-5" check comes before "sonnet"+"1m" — this is NOT a 1m variant
        # but the model name contains both "sonnet-5" and could match other paths
        result = get_model_pricing("claude-sonnet-5-beta")
        self.assertEqual(result, MODEL_PRICING["claude-sonnet-5"])


class TestCurrentModelIdPricing(unittest.TestCase):
    """Current-generation ids, Claude Code's bare aliases, and version boundaries."""

    def test_current_generation_ids(self):
        cases = {
            "claude-opus-5-5": (4.0, 20.0),
            "claude-opus-5": (5.0, 25.0),
            "claude-sonnet-5-5": (2.0, 10.0),
            "claude-haiku-5-5": (0.10, 0.50),
            "claude-fable-5-1": (10.0, 50.0),
        }
        for model, expected in cases.items():
            with self.subTest(model=model):
                self.assertEqual(get_model_pricing(model), expected)

    def test_haiku_5_5_variants_do_not_fall_back_to_haiku_4_5(self):
        for model in (
            "claude-haiku-5-5-20261101",
            "anthropic.claude-haiku-5-5",
            "claude-haiku-5.5",
        ):
            with self.subTest(model=model):
                self.assertEqual(get_model_pricing(model), (0.10, 0.50))

    def test_bare_aliases_track_current_models(self):
        cases = {
            "opus": (4.0, 20.0),
            "Opus": (4.0, 20.0),
            "sonnet": (2.0, 10.0),
            "sonnet[1m]": (2.0, 10.0),
            "haiku": (0.10, 0.50),
        }
        for model, expected in cases.items():
            with self.subTest(model=model):
                self.assertEqual(get_model_pricing(model), expected)

    def test_bare_opus_alias_inherits_opus_5_5_cache_read_rate(self):
        self.assertEqual(get_cache_read_multiplier("opus"), 0.05)

    def test_dotted_version_matches_hyphenated(self):
        self.assertEqual(get_model_pricing("claude-opus-5.5"), (4.0, 20.0))
        self.assertEqual(get_model_pricing("claude-sonnet-5.5"), (2.0, 10.0))

    def test_unlisted_newer_minor_is_not_priced_as_older_minor(self):
        # "sonnet-5" must not match "sonnet-5-6"; "opus-5-5" must not match "opus-5-50".
        self.assertEqual(get_model_pricing("claude-sonnet-5-6"), MODEL_PRICING["claude-sonnet"])
        self.assertEqual(get_model_pricing("claude-opus-5-50"), MODEL_PRICING["claude-opus"])

    def test_date_and_context_suffixes_still_match(self):
        self.assertEqual(get_model_pricing("claude-opus-5-5-20261001"), (4.0, 20.0))
        self.assertEqual(get_model_pricing("claude-sonnet-5-5[1m]"), (2.0, 10.0))


# ---------------------------------------------------------------------------
# _aggregate_requests_by_key
# ---------------------------------------------------------------------------


class TestAggregateRequestsByKey(unittest.TestCase):
    def test_empty_list(self):
        result = _aggregate_requests_by_key([], "model")
        self.assertEqual(dict(result), {})

    def test_single_request_by_model(self):
        req = _make_api_request_dict(model="claude-sonnet-4-6", input_tokens=100, output_tokens=50)
        result = _aggregate_requests_by_key([req], "model")
        self.assertIn("claude-sonnet-4-6", result)
        self.assertEqual(result["claude-sonnet-4-6"]["api_calls"], 1)
        self.assertEqual(result["claude-sonnet-4-6"]["input_tokens"], 100)
        self.assertEqual(result["claude-sonnet-4-6"]["output_tokens"], 50)

    def test_multiple_requests_same_key_summed(self):
        reqs = [
            _make_api_request_dict(model="claude-haiku-4-5", input_tokens=100, output_tokens=50),
            _make_api_request_dict(model="claude-haiku-4-5", input_tokens=200, output_tokens=80),
        ]
        result = _aggregate_requests_by_key(reqs, "model")
        self.assertEqual(result["claude-haiku-4-5"]["api_calls"], 2)
        self.assertEqual(result["claude-haiku-4-5"]["input_tokens"], 300)
        self.assertEqual(result["claude-haiku-4-5"]["output_tokens"], 130)

    def test_different_keys_stay_separate(self):
        reqs = [
            _make_api_request_dict(model="claude-haiku-4-5", input_tokens=100),
            _make_api_request_dict(model="claude-sonnet-4-6", input_tokens=200),
        ]
        result = _aggregate_requests_by_key(reqs, "model")
        self.assertEqual(len(result), 2)
        self.assertEqual(result["claude-haiku-4-5"]["input_tokens"], 100)
        self.assertEqual(result["claude-sonnet-4-6"]["input_tokens"], 200)

    def test_aggregate_by_session_id(self):
        reqs = [
            _make_api_request_dict(session_id="sess-1", input_tokens=50),
            _make_api_request_dict(session_id="sess-1", input_tokens=75),
            _make_api_request_dict(session_id="sess-2", input_tokens=100),
        ]
        result = _aggregate_requests_by_key(reqs, "session_id")
        self.assertEqual(result["sess-1"]["input_tokens"], 125)
        self.assertEqual(result["sess-2"]["input_tokens"], 100)

    def test_cache_tokens_summed(self):
        reqs = [
            _make_api_request_dict(cache_creation_tokens=30, cache_read_tokens=200),
            _make_api_request_dict(cache_creation_tokens=10, cache_read_tokens=100),
        ]
        result = _aggregate_requests_by_key(reqs, "model")
        agg = result["claude-sonnet-4-6"]
        self.assertEqual(agg["cache_creation_tokens"], 40)
        self.assertEqual(agg["cache_read_tokens"], 300)


# ---------------------------------------------------------------------------
# _aggregate_requests_by_session_and_model
# ---------------------------------------------------------------------------


class TestAggregateRequestsBySessionAndModel(unittest.TestCase):
    def test_empty_list(self):
        result = _aggregate_requests_by_session_and_model([])
        self.assertEqual(dict(result), {})

    def test_single_request(self):
        req = _make_api_request_dict(session_id="s1", model="claude-haiku-4-5", input_tokens=100)
        result = _aggregate_requests_by_session_and_model([req])
        key = ("s1", "claude-haiku-4-5")
        self.assertIn(key, result)
        self.assertEqual(result[key]["api_calls"], 1)
        self.assertEqual(result[key]["input_tokens"], 100)

    def test_same_session_same_model_summed(self):
        reqs = [
            _make_api_request_dict(session_id="s1", model="claude-sonnet-4-6", input_tokens=100),
            _make_api_request_dict(session_id="s1", model="claude-sonnet-4-6", input_tokens=150),
        ]
        result = _aggregate_requests_by_session_and_model(reqs)
        key = ("s1", "claude-sonnet-4-6")
        self.assertEqual(result[key]["api_calls"], 2)
        self.assertEqual(result[key]["input_tokens"], 250)

    def test_same_session_different_models_separate(self):
        reqs = [
            _make_api_request_dict(session_id="s1", model="claude-sonnet-4-6", input_tokens=100),
            _make_api_request_dict(session_id="s1", model="claude-haiku-4-5", input_tokens=50),
        ]
        result = _aggregate_requests_by_session_and_model(reqs)
        self.assertEqual(len(result), 2)
        self.assertIn(("s1", "claude-sonnet-4-6"), result)
        self.assertIn(("s1", "claude-haiku-4-5"), result)

    def test_different_sessions_same_model_separate(self):
        reqs = [
            _make_api_request_dict(session_id="s1", model="claude-haiku-4-5", input_tokens=100),
            _make_api_request_dict(session_id="s2", model="claude-haiku-4-5", input_tokens=200),
        ]
        result = _aggregate_requests_by_session_and_model(reqs)
        self.assertEqual(result[("s1", "claude-haiku-4-5")]["input_tokens"], 100)
        self.assertEqual(result[("s2", "claude-haiku-4-5")]["input_tokens"], 200)


# ---------------------------------------------------------------------------
# _calculate_totals
# ---------------------------------------------------------------------------


class TestCalculateTotals(unittest.TestCase):
    def test_empty_list(self):
        result = _calculate_totals([])
        self.assertEqual(result["api_calls"], 0)
        self.assertEqual(result["input"], 0)
        self.assertEqual(result["output"], 0)
        self.assertEqual(result["cache_creation"], 0)
        self.assertEqual(result["cache_read"], 0)

    def test_single_request(self):
        req = _make_api_request_dict(
            input_tokens=100,
            output_tokens=50,
            cache_creation_tokens=20,
            cache_read_tokens=300,
        )
        result = _calculate_totals([req])
        self.assertEqual(result["api_calls"], 1)
        self.assertEqual(result["input"], 100)
        self.assertEqual(result["output"], 50)
        self.assertEqual(result["cache_creation"], 20)
        self.assertEqual(result["cache_read"], 300)

    def test_multiple_requests_summed(self):
        reqs = [
            _make_api_request_dict(input_tokens=100, output_tokens=50),
            _make_api_request_dict(input_tokens=200, output_tokens=80),
            _make_api_request_dict(input_tokens=150, output_tokens=30),
        ]
        result = _calculate_totals(reqs)
        self.assertEqual(result["api_calls"], 3)
        self.assertEqual(result["input"], 450)
        self.assertEqual(result["output"], 160)


if __name__ == "__main__":
    unittest.main()
