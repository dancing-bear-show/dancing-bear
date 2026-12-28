"""Tests for ping/DNS/HTTP probes, health checks and the diagnosis run.

Tests for wifi/diagnostics_probes.py and wifi/diagnostics_report.py — parse, check, format, and run functions.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from tests.wifi_tests.shared_fixtures import FakeRunner
from wifi.diagnostics_probes import (
    DnsResult,
    HttpResult,
    PingResult,
    _build_ping_targets,
    _select_trace_target,
    dns_lookup,
    ping_target,
    run_diagnosis,
    trace_route,
)
from wifi.diagnostics_report import (
    DiagnoseConfig,
    _check_dns_health,
    _check_gateway_health,
    _check_http_health,
    _check_upstream_health,
)
from wifi.diagnostics_runners import CommandResult


class TestPingTarget(unittest.TestCase):
    def test_successful_ping(self):
        output = "5 packets transmitted, 5 packets received, 0.0% packet loss\nround-trip min/avg/max/stddev = 1.0/2.0/3.0/0.5 ms"
        runner = FakeRunner({"ping": CommandResult(stdout=output, stderr="", returncode=0)})
        result = ping_target("gateway", "192.168.1.1", count=5, runner=runner, timeout=10)
        self.assertEqual(result.label, "gateway")
        self.assertEqual(result.target, "192.168.1.1")
        self.assertAlmostEqual(result.loss_pct, 0.0)
        self.assertIsNone(result.error)

    def test_failed_ping_sets_error(self):
        runner = FakeRunner(
            {"ping": CommandResult(stdout="", stderr="host unreachable", returncode=1)}
        )
        result = ping_target("target", "10.0.0.1", count=3, runner=runner, timeout=5)
        self.assertIsNotNone(result.error)
        self.assertEqual(result.error, "host unreachable")


class TestBuildPingTargets(unittest.TestCase):
    def test_no_gateway(self):
        result = _build_ping_targets(None, ["8.8.8.8", "1.1.1.1"])
        self.assertEqual(len(result), 2)
        self.assertNotIn("gateway", [r[0] for r in result])

    def test_with_gateway(self):
        result = _build_ping_targets("192.168.1.1", ["8.8.8.8"])
        self.assertEqual(result[0], ("gateway", "192.168.1.1"))
        self.assertEqual(len(result), 2)

    def test_gateway_in_targets_deduplicated(self):
        result = _build_ping_targets("192.168.1.1", ["192.168.1.1", "8.8.8.8"])
        labels = [r[0] for r in result]
        self.assertIn("gateway", labels)
        self.assertNotIn("192.168.1.1", labels)

    def test_duplicate_targets_collapsed_preserving_order(self):
        result = _build_ping_targets(None, ["8.8.8.8", "1.1.1.1", "8.8.8.8"])
        self.assertEqual(result, [("8.8.8.8", "8.8.8.8"), ("1.1.1.1", "1.1.1.1")])

    def test_empty_gateway_treated_as_absent(self):
        result = _build_ping_targets("", ["8.8.8.8"])
        self.assertEqual(result, [("8.8.8.8", "8.8.8.8")])


class TestSelectTraceTarget(unittest.TestCase):
    def test_uses_explicit_target(self):
        config = DiagnoseConfig(ping_targets=["8.8.8.8"], trace_target="1.1.1.1")
        result = _select_trace_target(config, [("gateway", "192.168.1.1")])
        self.assertEqual(result, "1.1.1.1")

    def test_uses_second_target(self):
        config = DiagnoseConfig(ping_targets=["8.8.8.8"])
        ping_targets = [("gateway", "192.168.1.1"), ("8.8.8.8", "8.8.8.8")]
        result = _select_trace_target(config, ping_targets)
        self.assertEqual(result, "8.8.8.8")

    def test_uses_first_target_when_only_one(self):
        config = DiagnoseConfig(ping_targets=["8.8.8.8"])
        ping_targets = [("gateway", "192.168.1.1")]
        result = _select_trace_target(config, ping_targets)
        self.assertEqual(result, "192.168.1.1")

    def test_uses_dns_host_when_no_targets(self):
        config = DiagnoseConfig(ping_targets=[], dns_host="google.com")
        result = _select_trace_target(config, [])
        self.assertEqual(result, "google.com")

    def test_empty_trace_target_falls_through_to_ping_targets(self):
        config = DiagnoseConfig(ping_targets=["8.8.8.8"], trace_target="")
        ping_targets = [("gateway", "192.168.1.1"), ("8.8.8.8", "8.8.8.8")]
        self.assertEqual(_select_trace_target(config, ping_targets), "8.8.8.8")


class TestCheckGatewayHealth(unittest.TestCase):
    def test_no_gateway(self):
        result = _check_gateway_health(None, False)
        self.assertTrue(any("not detected" in f for f in result))

    def test_icmp_filtered_skips_check(self):
        result = _check_gateway_health(None, True)
        self.assertEqual(result, [])

    def test_high_loss(self):
        p = PingResult(
            label="gateway",
            target="192.168.1.1",
            transmitted=10,
            received=0,
            loss_pct=100.0,
            min_ms=None,
            avg_ms=None,
            max_ms=None,
        )
        result = _check_gateway_health(p, False)
        self.assertTrue(any("unstable" in f.lower() for f in result))

    def test_high_latency(self):
        p = PingResult(
            label="gateway",
            target="192.168.1.1",
            transmitted=10,
            received=10,
            loss_pct=0.0,
            min_ms=45.0,
            avg_ms=60.0,
            max_ms=80.0,
        )
        result = _check_gateway_health(p, False)
        self.assertTrue(any("latency" in f.lower() for f in result))

    def test_healthy(self):
        p = PingResult(
            label="gateway",
            target="192.168.1.1",
            transmitted=10,
            received=10,
            loss_pct=0.0,
            min_ms=1.0,
            avg_ms=2.0,
            max_ms=5.0,
        )
        result = _check_gateway_health(p, False)
        self.assertEqual(result, [])


class TestCheckUpstreamHealth(unittest.TestCase):
    def test_no_upstream_returns_empty(self):
        result = _check_upstream_health([], None)
        self.assertEqual(result, [])

    def test_backhaul_loss(self):
        upstream = [
            PingResult(
                label="8.8.8.8",
                target="8.8.8.8",
                transmitted=10,
                received=9,
                loss_pct=10.0,
                min_ms=20.0,
                avg_ms=25.0,
                max_ms=30.0,
            )
        ]
        gateway = PingResult(
            label="gateway",
            target="192.168.1.1",
            transmitted=10,
            received=10,
            loss_pct=0.0,
            min_ms=1.0,
            avg_ms=2.0,
            max_ms=3.0,
        )
        result = _check_upstream_health(upstream, gateway)
        self.assertTrue(any("backhaul" in f.lower() or "isp" in f.lower() for f in result))

    def test_high_internet_latency(self):
        upstream = [
            PingResult(
                label="8.8.8.8",
                target="8.8.8.8",
                transmitted=10,
                received=10,
                loss_pct=0.0,
                min_ms=100.0,
                avg_ms=150.0,
                max_ms=200.0,
            )
        ]
        result = _check_upstream_health(upstream, None)
        self.assertTrue(any("latency" in f.lower() for f in result))


class TestCheckDnsHealth(unittest.TestCase):
    def test_dns_error(self):
        dns = DnsResult(
            host="google.com", success=False, addresses=[], elapsed_ms=None, error="SERVFAIL"
        )
        result = _check_dns_health(dns)
        self.assertTrue(any("SERVFAIL" in f for f in result))

    def test_slow_dns(self):
        dns = DnsResult(host="google.com", success=True, addresses=["8.8.8.8"], elapsed_ms=250.0)
        result = _check_dns_health(dns)
        self.assertTrue(any("slow" in f.lower() for f in result))

    def test_healthy_dns(self):
        dns = DnsResult(host="google.com", success=True, addresses=["8.8.8.8"], elapsed_ms=10.0)
        result = _check_dns_health(dns)
        self.assertEqual(result, [])


class TestCheckHttpHealth(unittest.TestCase):
    def test_no_http(self):
        result = _check_http_health(None)
        self.assertEqual(result, [])

    def test_http_failure(self):
        http = HttpResult(
            url="https://test.com",
            success=False,
            status=None,
            elapsed_ms=None,
            bytes_read=None,
            error="Connection refused",
        )
        result = _check_http_health(http)
        self.assertTrue(any("failed" in f.lower() for f in result))

    def test_slow_http(self):
        http = HttpResult(
            url="https://test.com", success=True, status=200, elapsed_ms=1500.0, bytes_read=100
        )
        result = _check_http_health(http)
        self.assertTrue(any("slow" in f.lower() for f in result))

    def test_healthy_http(self):
        http = HttpResult(
            url="https://test.com", success=True, status=200, elapsed_ms=200.0, bytes_read=1024
        )
        result = _check_http_health(http)
        self.assertEqual(result, [])


class TestDnsLookup(unittest.TestCase):
    def test_keeps_first_seen_order_dedupes_and_skips_other_families(self):
        import socket

        infos = [
            (socket.AF_INET6, 1, 6, "", ("2001:db8::1", 0, 0, 0)),
            (socket.AF_INET, 1, 6, "", ("192.0.2.1", 0)),
            (socket.AF_INET6, 2, 17, "", ("2001:db8::1", 0, 0, 0)),
            (socket.AF_UNIX, 1, 0, "", ("uds-socket",)),
            (socket.AF_INET, 2, 17, "", ("192.0.2.1", 0)),
        ]
        with patch("wifi.diagnostics_probes.socket.getaddrinfo", return_value=infos):
            result = dns_lookup("example.com")
        self.assertTrue(result.success)
        self.assertEqual(result.addresses, ["2001:db8::1", "192.0.2.1"])

    def test_resolution_failure_returns_error_result(self):
        import socket

        with patch(
            "wifi.diagnostics_probes.socket.getaddrinfo",
            side_effect=socket.gaierror("Name or service not known"),
        ):
            result = dns_lookup("nonexistent.invalid")
        self.assertFalse(result.success)
        self.assertEqual(result.addresses, [])
        self.assertEqual(result.error, "Name or service not known")
        self.assertEqual(result.host, "nonexistent.invalid")
        self.assertIsNotNone(result.elapsed_ms)


class TestTraceRoute(unittest.TestCase):
    def test_traceroute_success(self):
        runner = FakeRunner(
            {
                "traceroute": CommandResult(
                    stdout="traceroute output\n1 192.168.1.1", stderr="", returncode=0
                )
            }
        )
        result = trace_route("8.8.8.8", runner=runner)
        self.assertTrue(result.success)
        self.assertIn("traceroute output", result.lines)

    def test_traceroute_falls_back_to_tracepath(self):
        runner = FakeRunner(
            {
                "traceroute": CommandResult(
                    stdout="", stderr="traceroute: not found", returncode=127
                ),
                "tracepath": CommandResult(stdout="tracepath output", stderr="", returncode=0),
            }
        )
        result = trace_route("8.8.8.8", runner=runner)
        self.assertTrue(result.success)

    def test_nonzero_exit_without_not_found_does_not_fall_back(self):
        runner = FakeRunner(
            {
                "traceroute": CommandResult(stdout="", stderr="network unreachable", returncode=1),
                "tracepath": CommandResult(stdout="tracepath output", stderr="", returncode=0),
            }
        )
        result = trace_route("8.8.8.8", runner=runner)
        self.assertFalse(result.success)
        self.assertEqual(result.error, "network unreachable")
        self.assertEqual([c[0] for c in runner.calls], ["traceroute"])

    def test_both_tools_missing_reports_tracepath_failure(self):
        runner = FakeRunner(
            {
                "traceroute": CommandResult(
                    stdout="", stderr="traceroute: not found", returncode=127
                ),
                "tracepath": CommandResult(
                    stdout="", stderr="tracepath: not found", returncode=127
                ),
            }
        )
        result = trace_route("8.8.8.8", runner=runner)
        self.assertFalse(result.success)
        self.assertEqual(result.error, "tracepath: not found")
        self.assertEqual(result.lines, [])
        self.assertEqual([c[0] for c in runner.calls], ["traceroute", "tracepath"])


class TestRunDiagnosis(unittest.TestCase):
    def test_full_run_without_wifi_trace_http(self):
        ping_result = PingResult(
            label="gateway",
            target="192.168.1.1",
            transmitted=4,
            received=4,
            loss_pct=0.0,
            min_ms=1.0,
            avg_ms=2.0,
            max_ms=3.0,
        )
        dns_result = DnsResult(
            host="google.com", success=True, addresses=["8.8.8.8"], elapsed_ms=5.0
        )

        mock_runner = MagicMock()
        mock_runner.run.return_value = CommandResult(stdout="", stderr="", returncode=1)

        config = DiagnoseConfig(
            ping_targets=["8.8.8.8"],
            gateway="192.168.1.1",
            include_wifi=False,
            include_trace=False,
            include_http=False,
            run_survey=False,
        )

        def fake_ping(label, target, count, runner, timeout):
            return ping_result

        def fake_dns(host):
            return dns_result

        with (
            patch("wifi.diagnostics_probes.ping_target", side_effect=fake_ping),
            patch("wifi.diagnostics_probes.detect_gateway", return_value="192.168.1.1"),
        ):
            report = run_diagnosis(config, runner=mock_runner, resolver=fake_dns)

        self.assertEqual(report.gateway, "192.168.1.1")
        self.assertIsNone(report.wifi)
        self.assertIsNone(report.trace)
        self.assertIsNone(report.http)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
