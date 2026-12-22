"""Tests for wifi gateway detection and wifi/ping output parsers.

Tests for wifi/diagnostics_probes.py and wifi/diagnostics_report.py — parse, check, format, and run functions.
"""

from __future__ import annotations

import unittest

from tests.wifi_tests.shared_fixtures import FakeRunner
from wifi.diagnostics_probes import (
    _extract_gateway_line,
    _parse_airport,
    _parse_gateway_from_line,
    _parse_iwconfig,
    _parse_nmcli,
    _parse_ping,
    collect_wifi_info,
    detect_gateway,
)
from wifi.diagnostics_runners import CommandResult


class TestParseGatewayFromLine(unittest.TestCase):
    def test_macos_gateway_colon(self):
        result = _parse_gateway_from_line("    gateway: 192.168.1.1")
        self.assertEqual(result, "192.168.1.1")

    def test_macos_gateway_no_colon(self):
        result = _parse_gateway_from_line("    gateway 192.168.1.1")
        self.assertEqual(result, "192.168.1.1")

    def test_linux_via_format(self):
        result = _parse_gateway_from_line("default via 192.168.0.1 dev eth0")
        self.assertEqual(result, "192.168.0.1")

    def test_no_gateway(self):
        result = _parse_gateway_from_line("some random line without gateway")
        self.assertIsNone(result)


class TestExtractGatewayLine(unittest.TestCase):
    def test_finds_gateway_line(self):
        text = "  interface: en0\n  gateway: 10.0.0.1\n  expire: 1200"
        result = _extract_gateway_line(text)
        self.assertEqual(result, "10.0.0.1")

    def test_finds_via_line(self):
        text = "10.0.0.0/24 dev eth0 proto kernel\ndefault via 10.0.0.1 dev eth0"
        result = _extract_gateway_line(text)
        self.assertEqual(result, "10.0.0.1")

    def test_returns_none_for_empty(self):
        result = _extract_gateway_line("")
        self.assertIsNone(result)

    def test_returns_none_for_no_match(self):
        result = _extract_gateway_line("interface: en0\nsome data")
        self.assertIsNone(result)


class TestDetectGateway(unittest.TestCase):
    def test_detects_gateway_from_route(self):
        runner = FakeRunner(
            {
                "route": CommandResult(
                    stdout="  gateway: 192.168.1.1\n  interface: en0", stderr="", returncode=0
                )
            }
        )
        result = detect_gateway(runner)
        self.assertEqual(result, "192.168.1.1")

    def test_falls_back_to_ip_route(self):
        runner = FakeRunner(
            {
                "route": CommandResult(stdout="no gateway info", stderr="", returncode=1),
                "ip": CommandResult(
                    stdout="default via 10.0.0.1 dev eth0", stderr="", returncode=0
                ),
            }
        )
        result = detect_gateway(runner)
        self.assertEqual(result, "10.0.0.1")

    def test_returns_none_when_no_gateway(self):
        runner = FakeRunner(
            {
                "route": CommandResult(stdout="", stderr="error", returncode=1),
                "ip": CommandResult(stdout="", stderr="error", returncode=1),
            }
        )
        result = detect_gateway(runner)
        self.assertIsNone(result)


class TestCollectWifiInfo(unittest.TestCase):
    def test_uses_airport(self):
        airport_output = "     SSID: MyNetwork\n     BSSID: aa:bb:cc:dd:ee:ff\n     channel: 6\n     agrCtlRSSI: -55\n     agrCtlNoise: -95\n     lastTxRate: 144"
        runner = FakeRunner()
        runner.responses[
            "/System/Library/PrivateFrameworks/Apple80211.framework/Versions/Current/Resources/airport"
        ] = CommandResult(stdout=airport_output, stderr="", returncode=0)
        result = collect_wifi_info(runner)
        self.assertIsNotNone(result)
        self.assertEqual(result.ssid, "MyNetwork")
        self.assertEqual(result.source, "airport")

    def test_falls_back_to_nmcli(self):
        nmcli_output = "yes:HomeNetwork:aa:bb:cc:dd:ee:ff:80:130 Mbit/s"
        runner = FakeRunner(
            {
                "/System/Library/PrivateFrameworks/Apple80211.framework/Versions/Current/Resources/airport": CommandResult(
                    stdout="", stderr="", returncode=1
                ),
                "nmcli": CommandResult(stdout=nmcli_output, stderr="", returncode=0),
            }
        )
        result = collect_wifi_info(runner)
        self.assertIsNotNone(result)
        self.assertEqual(result.source, "nmcli")

    def test_falls_back_to_iwconfig(self):
        iwconfig_output = 'wlan0 ESSID:"MyNet" Access Point: 11:22:33:44:55:66 Signal level=-60 dBm'
        runner = FakeRunner(
            {
                "/System/Library/PrivateFrameworks/Apple80211.framework/Versions/Current/Resources/airport": CommandResult(
                    stdout="", stderr="", returncode=1
                ),
                "nmcli": CommandResult(stdout="inactive:none:::", stderr="", returncode=0),
                "iwconfig": CommandResult(stdout=iwconfig_output, stderr="", returncode=0),
            }
        )
        result = collect_wifi_info(runner)
        self.assertIsNotNone(result)
        self.assertEqual(result.source, "iwconfig")

    def test_returns_none_when_all_fail(self):
        runner = FakeRunner(
            {
                "/System/Library/PrivateFrameworks/Apple80211.framework/Versions/Current/Resources/airport": CommandResult(
                    stdout="", stderr="", returncode=1
                ),
                "nmcli": CommandResult(stdout="inactive:none:::", stderr="", returncode=0),
                "iwconfig": CommandResult(stdout="no wireless extensions", stderr="", returncode=0),
            }
        )
        result = collect_wifi_info(runner)
        self.assertIsNone(result)


class TestParseAirport(unittest.TestCase):
    def test_parses_airport_output(self):
        text = "     SSID: TestNet\n     BSSID: 11:22:33:44:55:66\n     agrCtlRSSI: -65\n     agrCtlNoise: -90\n     lastTxRate: 200\n     channel: 6,1"
        info = _parse_airport(text)
        self.assertEqual(info.ssid, "TestNet")
        self.assertEqual(info.bssid, "11:22:33:44:55:66")
        self.assertEqual(info.rssi, -65)
        self.assertEqual(info.noise, -90)
        self.assertEqual(info.tx_rate, 200.0)
        self.assertEqual(info.channel, "6,1")
        self.assertEqual(info.source, "airport")

    def test_empty_output_yields_all_none_fields(self):
        info = _parse_airport("")
        self.assertIsNone(info.ssid)
        self.assertIsNone(info.bssid)
        self.assertIsNone(info.rssi)
        self.assertIsNone(info.noise)
        self.assertIsNone(info.tx_rate)
        self.assertIsNone(info.channel)
        self.assertEqual(info.source, "airport")
        self.assertEqual(info.raw, "")

    def test_non_numeric_values_become_none_while_valid_lines_kept(self):
        text = "SSID: Net\nagrCtlRSSI: n/a\nagrCtlNoise: -90\nlastTxRate: fast"
        info = _parse_airport(text)
        self.assertEqual(info.ssid, "Net")
        self.assertIsNone(info.rssi)
        self.assertEqual(info.noise, -90)
        self.assertIsNone(info.tx_rate)

    def test_lines_without_separator_are_skipped(self):
        text = "garbage line\nSSID: Net\nanother one"
        info = _parse_airport(text)
        self.assertEqual(info.ssid, "Net")
        self.assertIsNone(info.bssid)


class TestParseNmcli(unittest.TestCase):
    def test_parses_active_connection(self):
        text = "yes:HomeNet:aa:bb:cc:dd:ee:ff:70:130 Mbit/s"
        result = _parse_nmcli(text)
        self.assertIsNotNone(result)
        self.assertEqual(result.ssid, "HomeNet")
        self.assertEqual(result.source, "nmcli")

    def test_skips_inactive(self):
        text = "no:InactiveNet:aa:bb:cc:dd:ee:ff:60:100 Mbit/s"
        result = _parse_nmcli(text)
        self.assertIsNone(result)

    def test_returns_none_when_short_line(self):
        text = "yes:only"
        result = _parse_nmcli(text)
        self.assertIsNone(result)


class TestParseIwconfig(unittest.TestCase):
    def test_parses_iwconfig_output(self):
        text = 'wlan0  ESSID:"TestNet"\n       Access Point: 11:22:33:44:55:66\n       Bit Rate=54 Mb/s   Signal level=-60 dBm'
        result = _parse_iwconfig(text)
        self.assertIsNotNone(result)
        self.assertEqual(result.ssid, "TestNet")
        self.assertEqual(result.bssid, "11:22:33:44:55:66")
        self.assertEqual(result.rssi, -60)

    def test_returns_none_for_no_info(self):
        result = _parse_iwconfig("no wireless extensions")
        self.assertIsNone(result)


class TestParsePing(unittest.TestCase):
    def test_parses_standard_ping_output(self):
        text = "5 packets transmitted, 5 packets received, 0.0% packet loss\nround-trip min/avg/max/stddev = 1.234/2.345/3.456/0.123 ms"
        tx, rx, loss, mn, avg, mx = _parse_ping(text)
        self.assertEqual(tx, 5)
        self.assertEqual(rx, 5)
        self.assertAlmostEqual(loss, 0.0)
        self.assertAlmostEqual(mn, 1.234)
        self.assertAlmostEqual(avg, 2.345)
        self.assertAlmostEqual(mx, 3.456)

    def test_parses_with_packet_loss(self):
        text = "10 packets transmitted, 7 received, 30.0% packet loss\nrtt min/avg/max/mdev = 10.0/20.0/30.0/5.0 ms"
        tx, rx, loss, _mn, _avg, _mx = _parse_ping(text)
        self.assertEqual(tx, 10)
        self.assertEqual(rx, 7)
        self.assertAlmostEqual(loss, 30.0)

    def test_parses_bytes_input(self):
        text = b"5 packets transmitted, 5 packets received, 0.0% packet loss"
        tx, rx, _loss, _mn, _avg, _mx = _parse_ping(text)
        self.assertEqual(tx, 5)
        self.assertEqual(rx, 5)

    def test_empty_returns_zeros(self):
        tx, rx, loss, _mn, _avg, _mx = _parse_ping("")
        self.assertEqual(tx, 0)
        self.assertEqual(rx, 0)
        self.assertIsNone(loss)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
