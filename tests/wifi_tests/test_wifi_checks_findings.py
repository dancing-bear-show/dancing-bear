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


def _ping(label: str, loss: float | None, avg: float | None) -> PingResult:
    received = 10 if loss is None else round(10 * (1 - loss / 100))
    return PingResult(
        label=label,
        target="10.0.0.1",
        transmitted=10,
        received=received,
        loss_pct=loss,
        min_ms=None,
        avg_ms=avg,
        max_ms=None,
    )


def _findings(
    pings: list[PingResult],
    *,
    icmp_filtered: bool = False,
    dns: DnsResult | None = None,
    http: HttpResult | None = None,
) -> list[str]:
    return derive_findings(
        DiagnoseResults(
            gateway="192.168.1.1",
            ping_results=pings,
            icmp_filtered=icmp_filtered,
            dns=dns
            or DnsResult(host="google.com", success=True, addresses=["8.8.8.8"], elapsed_ms=10.0),
            trace=None,
            http=http,
        )
    )


HEALTHY = "Link looks healthy: low loss to gateway and upstream targets."


class TestDeriveFindingsSadPaths(unittest.TestCase):
    def test_missing_gateway_ping_reports_not_detected(self):
        self.assertEqual(
            _findings([_ping("8.8.8.8", 0.0, 20.0)]),
            ["Gateway not detected; verify you are connected to Wi-Fi."],
        )
        self.assertEqual(_findings([_ping("gateway", 0.0, 2.0)]), [HEALTHY])

    def test_icmp_filtered_suppresses_missing_gateway_finding(self):
        findings = _findings([], icmp_filtered=True)
        self.assertEqual(len(findings), 1)
        self.assertIn("ICMP likely filtered", findings[0])

    def test_gateway_loss_at_threshold_is_unstable(self):
        self.assertEqual(_findings([_ping("gateway", 19.9, 2.0)]), [HEALTHY])
        findings = _findings([_ping("gateway", 20.0, 2.0)])
        self.assertEqual(len(findings), 1)
        self.assertIn("20.0% loss to gateway", findings[0])

    def test_gateway_loss_unknown_reports_full_loss(self):
        findings = _findings([_ping("gateway", None, None)])
        self.assertEqual(len(findings), 1)
        self.assertIn("100.0% loss to gateway", findings[0])

    def test_gateway_latency_above_50ms_is_high(self):
        self.assertEqual(_findings([_ping("gateway", 0.0, 50.0)]), [HEALTHY])
        self.assertEqual(
            _findings([_ping("gateway", 0.0, 50.1)]),
            ["Wi-Fi link latency is high (avg 50.1 ms to gateway)."],
        )

    def test_upstream_loss_with_healthy_gateway_blames_backhaul(self):
        gw = _ping("gateway", 0.0, 2.0)
        self.assertEqual(_findings([gw, _ping("8.8.8.8", 9.9, 20.0)]), [HEALTHY])
        self.assertEqual(
            _findings([gw, _ping("8.8.8.8", 10.0, 20.0)]),
            [
                "Backhaul/ISP loss detected (10.0% to 8.8.8.8). Gateway looks fine, so upstream is suspect."
            ],
        )

    def test_upstream_loss_not_blamed_when_gateway_lossy(self):
        upstream = _ping("8.8.8.8", 30.0, 20.0)
        # Positive control: with a clean gateway (< 5% loss) the same upstream loss is reported.
        clean = _findings([_ping("gateway", 4.0, 2.0), upstream])
        self.assertTrue(any("Backhaul/ISP loss detected" in f for f in clean))
        lossy = _findings([_ping("gateway", 6.0, 2.0), upstream])
        self.assertFalse(any("Backhaul" in f for f in lossy))

    def test_upstream_latency_above_120ms_is_high(self):
        gw = _ping("gateway", 0.0, 2.0)
        self.assertEqual(_findings([gw, _ping("8.8.8.8", 0.0, 120.0)]), [HEALTHY])
        self.assertEqual(
            _findings([gw, _ping("8.8.8.8", 0.0, 121.0)]),
            ["High internet latency (avg 121.0 ms to 8.8.8.8)."],
        )

    def test_dns_error_is_reported(self):
        dns = DnsResult(
            host="example.com", success=False, addresses=[], elapsed_ms=None, error="NXDOMAIN"
        )
        self.assertEqual(
            _findings([_ping("gateway", 0.0, 2.0)], dns=dns),
            ["DNS lookup failed for example.com: NXDOMAIN"],
        )

    def test_dns_slow_threshold_is_200ms(self):
        gw = [_ping("gateway", 0.0, 2.0)]
        ok = DnsResult(host="google.com", success=True, addresses=[], elapsed_ms=200.0)
        slow = DnsResult(host="google.com", success=True, addresses=[], elapsed_ms=200.1)
        self.assertEqual(_findings(gw, dns=ok), [HEALTHY])
        self.assertEqual(
            _findings(gw, dns=slow),
            ["DNS responses feel slow (200.1 ms). Consider switching resolvers."],
        )

    def test_http_failure_and_slow_handshake(self):
        gw = [_ping("gateway", 0.0, 2.0)]
        ok = HttpResult(url="https://x", success=True, status=200, elapsed_ms=1200.0, bytes_read=1)
        failed = HttpResult(
            url="https://x",
            success=False,
            status=None,
            elapsed_ms=None,
            bytes_read=None,
            error="timeout",
        )
        slow = HttpResult(
            url="https://x", success=True, status=200, elapsed_ms=1201.0, bytes_read=1
        )
        self.assertEqual(_findings(gw, http=ok), [HEALTHY])
        self.assertEqual(_findings(gw, http=failed), ["HTTPS fetch failed (timeout)."])
        self.assertEqual(_findings(gw, http=slow), ["HTTPS handshake/TTFB is slow (1201 ms)."])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
