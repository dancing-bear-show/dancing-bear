"""Tests for findings derivation, condition scoring and ICMP-filter detection.

Tests for wifi/diagnostics_probes.py and wifi/diagnostics_report.py — parse, check, format, and run functions.
"""

from __future__ import annotations

import unittest

from wifi.diagnostics_probes import (
    DnsResult,
    HttpResult,
    PingResult,
)
from wifi.diagnostics_report import (
    DiagnoseResults,
    _detect_icmp_filtered,
    _score_ping,
    compute_condition,
    derive_findings,
)


class TestDeriveFindingsEdgeCases(unittest.TestCase):
    def test_derive_findings_no_issues(self):
        ping_results = [
            PingResult(
                label="gateway",
                target="192.168.1.1",
                transmitted=10,
                received=10,
                loss_pct=0.0,
                min_ms=1.0,
                avg_ms=2.0,
                max_ms=5.0,
            ),
            PingResult(
                label="8.8.8.8",
                target="8.8.8.8",
                transmitted=10,
                received=10,
                loss_pct=0.0,
                min_ms=20.0,
                avg_ms=25.0,
                max_ms=30.0,
            ),
        ]
        dns = DnsResult(host="google.com", success=True, addresses=["8.8.8.8"], elapsed_ms=10.0)
        findings = derive_findings(
            DiagnoseResults(
                gateway="192.168.1.1",
                ping_results=ping_results,
                icmp_filtered=False,
                dns=dns,
                trace=None,
                http=None,
            )
        )
        self.assertTrue(any("healthy" in f.lower() for f in findings))

    def test_derive_findings_icmp_filtered_note(self):
        dns = DnsResult(host="google.com", success=True, addresses=["8.8.8.8"], elapsed_ms=10.0)
        findings = derive_findings(
            DiagnoseResults(
                gateway="192.168.1.1",
                ping_results=[],
                icmp_filtered=True,
                dns=dns,
                trace=None,
                http=None,
            )
        )
        self.assertTrue(any("icmp" in f.lower() for f in findings))


class TestComputeCondition(unittest.TestCase):
    def test_good_condition(self):
        ping = [
            PingResult(
                label="gateway",
                target="192.168.1.1",
                transmitted=10,
                received=10,
                loss_pct=0.0,
                min_ms=1.0,
                avg_ms=5.0,
                max_ms=10.0,
            )
        ]
        dns = DnsResult(host="google.com", success=True, addresses=["8.8.8.8"], elapsed_ms=10.0)
        result = compute_condition(ping_results=ping, icmp_filtered=False, http=None, dns=dns)
        self.assertEqual(result, "good")

    def test_poor_condition_with_dns_slow(self):
        ping = []
        dns = DnsResult(host="google.com", success=True, addresses=[], elapsed_ms=450.0)
        result = compute_condition(ping_results=ping, icmp_filtered=False, http=None, dns=dns)
        self.assertEqual(result, "poor")

    def test_bad_condition_with_packet_loss(self):
        ping = [
            PingResult(
                label="gateway",
                target="192.168.1.1",
                transmitted=10,
                received=3,
                loss_pct=70.0,
                min_ms=None,
                avg_ms=None,
                max_ms=None,
            )
        ]
        dns = DnsResult(host="google.com", success=True, addresses=["8.8.8.8"], elapsed_ms=10.0)
        result = compute_condition(ping_results=ping, icmp_filtered=False, http=None, dns=dns)
        self.assertEqual(result, "bad")

    def test_icmp_filtered_condition(self):
        dns = DnsResult(host="google.com", success=True, addresses=["8.8.8.8"], elapsed_ms=10.0)
        result = compute_condition(ping_results=[], icmp_filtered=True, http=None, dns=dns)
        self.assertIn("icmp", result.lower())

    def test_http_bad_degrades_condition(self):
        ping = []
        dns = DnsResult(host="google.com", success=True, addresses=["8.8.8.8"], elapsed_ms=10.0)
        http = HttpResult(
            url="https://test.com",
            success=False,
            status=None,
            elapsed_ms=None,
            bytes_read=None,
            error="timeout",
        )
        result = compute_condition(ping_results=ping, icmp_filtered=False, http=http, dns=dns)
        self.assertIn(result, ("poor", "bad"))


class TestDetectIcmpFiltered(unittest.TestCase):
    def test_empty_survey_returns_false(self):
        result = _detect_icmp_filtered([], None)
        self.assertFalse(result)

    def test_high_gateway_loss_with_upstream_ok(self):
        survey = [
            PingResult(
                label="survey-gateway",
                target="192.168.1.1",
                transmitted=4,
                received=0,
                loss_pct=100.0,
                min_ms=None,
                avg_ms=None,
                max_ms=None,
            ),
            PingResult(
                label="survey-8.8.8.8",
                target="8.8.8.8",
                transmitted=4,
                received=4,
                loss_pct=0.0,
                min_ms=20.0,
                avg_ms=25.0,
                max_ms=30.0,
            ),
        ]
        result = _detect_icmp_filtered(survey, None)
        self.assertTrue(result)

    def test_low_gateway_loss_not_filtered(self):
        survey = [
            PingResult(
                label="survey-gateway",
                target="192.168.1.1",
                transmitted=4,
                received=4,
                loss_pct=0.0,
                min_ms=1.0,
                avg_ms=2.0,
                max_ms=3.0,
            ),
        ]
        result = _detect_icmp_filtered(survey, None)
        self.assertFalse(result)


class TestScorePing(unittest.TestCase):
    def test_good_ping(self):
        p = PingResult(
            label="x",
            target="1.1.1.1",
            transmitted=5,
            received=5,
            loss_pct=0.0,
            min_ms=1.0,
            avg_ms=10.0,
            max_ms=20.0,
        )
        self.assertEqual(_score_ping(p), 0)

    def test_poor_ping(self):
        p = PingResult(
            label="x",
            target="1.1.1.1",
            transmitted=5,
            received=4,
            loss_pct=20.0,
            min_ms=10.0,
            avg_ms=50.0,
            max_ms=100.0,
        )
        self.assertEqual(_score_ping(p), 1)

    def test_bad_ping_no_loss_data(self):
        p = PingResult(
            label="x",
            target="1.1.1.1",
            transmitted=5,
            received=0,
            loss_pct=None,
            min_ms=None,
            avg_ms=None,
            max_ms=None,
        )
        self.assertEqual(_score_ping(p), 2)

    def test_bad_ping_high_latency(self):
        p = PingResult(
            label="x",
            target="1.1.1.1",
            transmitted=5,
            received=5,
            loss_pct=5.0,
            min_ms=100.0,
            avg_ms=250.0,
            max_ms=400.0,
        )
        self.assertEqual(_score_ping(p), 1)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
