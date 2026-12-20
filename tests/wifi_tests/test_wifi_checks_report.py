"""Tests for wifi report formatting, rendering and serialisation.

Tests for wifi/diagnostics_probes.py and wifi/diagnostics_report.py — parse, check, format, and run functions.
"""

from __future__ import annotations

import unittest

from wifi.diagnostics_probes import (
    DnsResult,
    HttpResult,
    PingResult,
    TraceResult,
    WifiInfo,
    _safe_float,
    _safe_int,
)
from wifi.diagnostics_report import (
    Report,
    _loss_bar,
    format_dns,
    format_http,
    format_ping,
    format_report,
    format_wifi,
    render_report,
    report_to_dict,
)


class TestLossBar(unittest.TestCase):
    def test_zero_loss_full_bar(self):
        result = _loss_bar(0.0)
        self.assertTrue(result.startswith("["))
        self.assertIn("#", result)

    def test_100_loss_empty_bar(self):
        result = _loss_bar(100.0)
        self.assertIn(".", result)
        self.assertNotIn("#", result)

    def test_none_loss_question_marks(self):
        result = _loss_bar(None)
        self.assertIn("?", result)


class TestFormatWifi(unittest.TestCase):
    def test_full_wifi_info(self):
        info = WifiInfo(
            ssid="TestNet",
            bssid="aa:bb:cc:dd:ee:ff",
            rssi=-60,
            noise=-90,
            tx_rate=150.0,
            channel="6",
            source="airport",
        )
        result = format_wifi(info)
        self.assertIn("TestNet", result)
        self.assertIn("-60 dBm", result)
        self.assertIn("150 Mbps", result)
        self.assertIn("Channel=6", result)

    def test_minimal_wifi_info(self):
        info = WifiInfo(
            ssid=None, bssid=None, rssi=None, noise=None, tx_rate=None, channel=None, source="test"
        )
        result = format_wifi(info)
        self.assertIn("source=test", result)


class TestFormatDns(unittest.TestCase):
    def test_success(self):
        dns = DnsResult(
            host="google.com", success=True, addresses=["8.8.8.8", "8.8.4.4"], elapsed_ms=5.0
        )
        result = format_dns(dns)
        self.assertIn("google.com", result)
        self.assertIn("8.8.8.8", result)
        self.assertIn("5.0 ms", result)

    def test_failure(self):
        dns = DnsResult(
            host="google.com", success=False, addresses=[], elapsed_ms=10.0, error="NXDOMAIN"
        )
        result = format_dns(dns)
        self.assertIn("FAILED", result)
        self.assertIn("NXDOMAIN", result)

    def test_success_no_addresses(self):
        dns = DnsResult(host="google.com", success=True, addresses=[], elapsed_ms=5.0)
        result = format_dns(dns)
        self.assertIn("n/a", result)


class TestFormatHttp(unittest.TestCase):
    def test_success(self):
        http = HttpResult(
            url="https://test.com", success=True, status=200, elapsed_ms=150.0, bytes_read=1024
        )
        result = format_http(http)
        self.assertIn("200 OK", result)
        self.assertIn("150 ms", result)
        self.assertIn("1024 bytes", result)

    def test_success_no_status(self):
        http = HttpResult(
            url="https://test.com", success=True, status=None, elapsed_ms=None, bytes_read=None
        )
        result = format_http(http)
        self.assertIn("ok", result)

    def test_failure(self):
        http = HttpResult(
            url="https://test.com",
            success=False,
            status=None,
            elapsed_ms=None,
            bytes_read=None,
            error="timeout",
        )
        result = format_http(http)
        self.assertIn("failed", result)
        self.assertIn("timeout", result)


class TestFormatPing(unittest.TestCase):
    def test_with_stats(self):
        p = PingResult(
            label="gateway",
            target="192.168.1.1",
            transmitted=5,
            received=5,
            loss_pct=0.0,
            min_ms=1.0,
            avg_ms=2.5,
            max_ms=4.0,
        )
        result = format_ping(p)
        self.assertIn("gateway", result)
        self.assertIn("0.0%", result)
        self.assertIn("2.5 ms", result)

    def test_with_error(self):
        p = PingResult(
            label="target",
            target="1.1.1.1",
            transmitted=5,
            received=0,
            loss_pct=100.0,
            min_ms=None,
            avg_ms=None,
            max_ms=None,
            error="host unreachable",
        )
        result = format_ping(p)
        self.assertIn("host unreachable", result)

    def test_none_loss(self):
        p = PingResult(
            label="target",
            target="1.1.1.1",
            transmitted=0,
            received=0,
            loss_pct=None,
            min_ms=None,
            avg_ms=None,
            max_ms=None,
        )
        result = format_ping(p)
        self.assertIn("loss ?:??%", result)


class TestRenderReport(unittest.TestCase):
    def test_renders_full_report(self):
        ping = PingResult(
            label="gateway",
            target="192.168.1.1",
            transmitted=5,
            received=5,
            loss_pct=0.0,
            min_ms=1.0,
            avg_ms=2.0,
            max_ms=5.0,
        )
        dns = DnsResult(host="google.com", success=True, addresses=["8.8.8.8"], elapsed_ms=5.0)
        wifi = WifiInfo(
            ssid="TestNet",
            bssid=None,
            rssi=-55,
            noise=None,
            tx_rate=None,
            channel=None,
            source="airport",
        )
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
            )
        ]
        trace = TraceResult(target="8.8.8.8", success=True, lines=["1 192.168.1.1 1ms"])
        http = HttpResult(
            url="https://test.com", success=True, status=200, elapsed_ms=100.0, bytes_read=512
        )
        report = Report(
            timestamp="2025-01-01 12:00:00",
            gateway="192.168.1.1",
            wifi=wifi,
            ping_results=[ping],
            dns=dns,
            trace=trace,
            http=http,
            survey_results=survey,
            findings=["Link looks healthy"],
            condition="good",
        )
        result = render_report(report)
        self.assertIn("Wi-Fi Doctor", result)
        self.assertIn("good", result)
        self.assertIn("TestNet", result)
        self.assertIn("ICMP survey", result)
        self.assertIn("Trace →", result)
        self.assertIn("HTTPS smoke", result)

    def test_format_report_alias(self):
        dns = DnsResult(host="google.com", success=True, addresses=["8.8.8.8"], elapsed_ms=5.0)
        report = Report(
            timestamp="2025-01-01",
            gateway=None,
            wifi=None,
            ping_results=[],
            dns=dns,
            trace=None,
            http=None,
            survey_results=[],
            findings=[],
            condition="unknown",
        )
        result = format_report(report)
        self.assertIsInstance(result, str)

    def test_trace_with_error_no_lines(self):
        dns = DnsResult(host="google.com", success=True, addresses=["8.8.8.8"], elapsed_ms=5.0)
        trace = TraceResult(target="8.8.8.8", success=False, lines=[], error="traceroute not found")
        report = Report(
            timestamp="2025-01-01",
            gateway=None,
            wifi=None,
            ping_results=[],
            dns=dns,
            trace=trace,
            http=None,
            survey_results=[],
            findings=["test"],
            condition="unknown",
        )
        result = render_report(report)
        self.assertIn("traceroute not found", result)


class TestReportToDict(unittest.TestCase):
    def test_converts_report(self):
        dns = DnsResult(host="google.com", success=True, addresses=["8.8.8.8"], elapsed_ms=5.0)
        report = Report(
            timestamp="2025-01-01",
            gateway="192.168.1.1",
            wifi=None,
            ping_results=[],
            dns=dns,
            trace=None,
            http=None,
            survey_results=[],
            findings=["healthy"],
            condition="good",
        )
        d = report_to_dict(report)
        self.assertIsInstance(d, dict)
        self.assertEqual(d["gateway"], "192.168.1.1")
        self.assertEqual(d["condition"], "good")


class TestSafeIntFloat(unittest.TestCase):
    def test_safe_int_valid(self):
        self.assertEqual(_safe_int("42"), 42)
        self.assertEqual(_safe_int("-10"), -10)

    def test_safe_int_invalid(self):
        self.assertIsNone(_safe_int("abc"))
        self.assertIsNone(_safe_int(None))

    def test_safe_float_valid(self):
        self.assertAlmostEqual(_safe_float("3.14"), 3.14)

    def test_safe_float_invalid(self):
        self.assertIsNone(_safe_float("abc"))
        self.assertIsNone(_safe_float(None))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
