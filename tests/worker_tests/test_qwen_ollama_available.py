"""ollama_available: the public, never-raising availability probe.

Two layers are exercised: the _ollama_tags seam (patched where ollama_available
looks it up) for the classification rules, and urllib.request.urlopen for the
real transport path. No test touches the network.
"""

from __future__ import annotations

import http.client
import json
import os
import unittest
import unittest.mock as mock
import urllib.error

from tests.worker_tests.qwen_fixtures import FakeResponse, http_error
from worker.qwen import ollama
from worker.qwen.contract import DEFAULT_OLLAMA_HOST, OLLAMA_HOST_ENV, QwenTransientError
from worker.qwen.ollama import ollama_available

MODEL = "qwen-test:1b"
OTHER = "other-model:7b"


def tags(*names: str) -> dict[str, object]:
    return {"models": [{"name": name, "digest": "d"} for name in names]}


class TestClassification(unittest.TestCase):
    """Answers derived from what _ollama_tags returns or raises."""

    def probe(self, result=None, error: BaseException | None = None, **kwargs) -> bool:
        seam = mock.patch.object(ollama, "_ollama_tags", return_value=result, side_effect=error)
        with seam as tags_seam:
            answer = ollama_available(**kwargs)
        self.assertEqual(tags_seam.call_count, 1)
        return answer

    def test_reachable_without_model_is_true(self):
        self.assertIs(self.probe(tags(MODEL)), True)

    def test_reachable_with_no_models_installed_is_true_when_no_model_asked(self):
        self.assertIs(self.probe({"models": []}), True)

    def test_listed_model_is_true(self):
        self.assertIs(self.probe(tags(OTHER, MODEL), model=MODEL), True)

    def test_unlisted_model_is_false(self):
        self.assertIs(self.probe(tags(OTHER), model=MODEL), False)

    def test_model_requested_but_none_installed_is_false(self):
        self.assertIs(self.probe({"models": []}, model=MODEL), False)

    def test_model_match_is_exact_not_prefix(self):
        self.assertIs(self.probe(tags("qwen-test:1b-q4"), model=MODEL), False)

    def test_connection_error_is_false(self):
        self.assertIs(self.probe(error=ConnectionError("refused")), False)

    def test_timeout_is_false(self):
        self.assertIs(self.probe(error=TimeoutError("timed out")), False)

    def test_other_oserror_is_false(self):
        self.assertIs(self.probe(error=OSError("network unreachable")), False)

    def test_malformed_body_is_false(self):
        self.assertIs(self.probe(error=QwenTransientError("malformed response body")), False)

    def test_http_exception_is_false(self):
        self.assertIs(self.probe(error=http.client.BadStatusLine("garbage")), False)
        self.assertIs(self.probe(error=http.client.IncompleteRead(b"x")), False)

    def test_models_not_a_list_is_false_not_an_exception(self):
        for bad in (
            {"models": "qwen"},
            {"models": None},
            {"models": {"name": MODEL}},
            {},
            {"models": 3},
        ):
            with self.subTest(body=bad):
                self.assertIs(self.probe(bad), False)
                self.assertIs(self.probe(bad, model=MODEL), False)

    def test_models_with_non_object_entries_is_false_not_an_exception(self):
        for bad in ([MODEL], [1, 2], [None], [{"name": MODEL}, "stray"]):
            with self.subTest(models=bad):
                self.assertIs(self.probe({"models": bad}), False)
                self.assertIs(self.probe({"models": bad}, model=MODEL), False)

    def test_entry_without_name_does_not_match(self):
        self.assertIs(self.probe({"models": [{"digest": "d"}]}, model=MODEL), False)

    def test_unexpected_programming_error_is_not_swallowed(self):
        """Only the documented transport failures map to False."""
        with mock.patch.object(ollama, "_ollama_tags", side_effect=KeyError("bug")):
            with self.assertRaises(KeyError):
                ollama_available()


class TestHostAndTimeout(unittest.TestCase):
    def call(self, **kwargs) -> mock.MagicMock:
        with mock.patch.object(ollama, "_ollama_tags", return_value=tags(MODEL)) as seam:
            ollama_available(**kwargs)
        return seam

    def test_host_defaults_to_default_host_without_env(self):
        env = {k: v for k, v in os.environ.items() if k != OLLAMA_HOST_ENV}
        with mock.patch.dict(os.environ, env, clear=True):
            seam = self.call()
        self.assertEqual(seam.call_args.args[0], DEFAULT_OLLAMA_HOST)

    def test_host_read_from_env_var_at_call_time(self):
        with mock.patch.dict(os.environ, {OLLAMA_HOST_ENV: "http://127.0.0.1:19999"}):
            seam = self.call()
        self.assertEqual(seam.call_args.args[0], "http://127.0.0.1:19999")

    def test_explicit_host_beats_env(self):
        with mock.patch.dict(os.environ, {OLLAMA_HOST_ENV: "http://127.0.0.1:19999"}):
            seam = self.call(host="http://127.0.0.1:20000")
        self.assertEqual(seam.call_args.args[0], "http://127.0.0.1:20000")

    def test_default_timeout_is_three_seconds(self):
        seam = self.call()
        self.assertEqual(seam.call_args.args[1], 3.0)

    def test_custom_timeout_is_passed_through(self):
        seam = self.call(timeout=0.5)
        self.assertEqual(seam.call_args.args[1], 0.5)


class TestRealTransport(unittest.TestCase):
    """The same answers through ollama._ollama_get with urlopen replaced."""

    def probe(self, **kwargs) -> bool:
        return ollama_available(host="http://127.0.0.1:1", **kwargs)

    def test_reachable_and_model_listed(self):
        body = json.dumps(tags(MODEL)).encode("utf-8")
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(body)) as urlopen:
            self.assertIs(self.probe(model=MODEL), True)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:1/api/tags")
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 3.0)

    def test_bare_hostname_is_false_not_an_exception(self):
        with mock.patch("urllib.request.urlopen") as urlopen:
            self.assertIs(ollama_available(host="ollama-host"), False)
        urlopen.assert_not_called()

    def test_model_not_listed(self):
        body = json.dumps(tags(OTHER)).encode("utf-8")
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(body)):
            self.assertIs(self.probe(model=MODEL), False)

    def test_connection_refused(self):
        refused = urllib.error.URLError(ConnectionRefusedError("refused"))
        with mock.patch("urllib.request.urlopen", side_effect=refused):
            self.assertIs(self.probe(), False)

    def test_socket_timeout(self):
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
            self.assertIs(self.probe(), False)

    def test_malformed_json_body(self):
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(b"<html>nope</html>")):
            self.assertIs(self.probe(), False)

    def test_non_object_json_body(self):
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(b"[1, 2]")):
            self.assertIs(self.probe(), False)

    def test_non_http_peer_on_the_port(self):
        with mock.patch("urllib.request.urlopen", side_effect=http.client.BadStatusLine("SSH-2.0")):
            self.assertIs(self.probe(), False)

    def test_http_error_status(self):
        with mock.patch("urllib.request.urlopen", side_effect=http_error(500)):
            self.assertIs(self.probe(), False)


class TestUntaggedModelNames(unittest.TestCase):
    """Ollama resolves an untagged name to ':latest'; an explicit tag stays exact."""

    def probe(self, installed: str, wanted: str) -> bool:
        with mock.patch.object(ollama, "_ollama_tags", return_value=tags(installed)):
            return ollama_available(model=wanted)

    def test_untagged_request_matches_latest(self):
        self.assertIs(self.probe("llama3:latest", "llama3"), True)

    def test_untagged_request_does_not_match_other_tag(self):
        self.assertIs(self.probe("llama3:8b", "llama3"), False)

    def test_explicit_tag_stays_exact(self):
        self.assertIs(self.probe("llama3:latest", "llama3:8b"), False)
        self.assertIs(self.probe("llama3:8b", "llama3:8b"), True)

    def test_registry_port_is_not_mistaken_for_a_tag(self):
        self.assertIs(
            self.probe("localhost:5000/team/llama3:latest", "localhost:5000/team/llama3"), True
        )

    def test_non_string_listed_name_is_ignored(self):
        with mock.patch.object(ollama, "_ollama_tags", return_value={"models": [{"name": 5}]}):
            self.assertIs(ollama_available(model="llama3"), False)


class TestEndpointIdentity(unittest.TestCase):
    def test_strips_credentials_query_and_fragment(self):
        self.assertEqual(
            ollama.endpoint_identity("http://user:pw@Host.Example:8080/p/?k=v#f"),
            "http://host.example:8080/p",
        )

    def test_default_ports_are_explicit(self):
        self.assertEqual(ollama.endpoint_identity("http://h"), "http://h:80")
        self.assertEqual(ollama.endpoint_identity("https://h/"), "https://h:443")

    def test_equivalent_spellings_agree(self):
        self.assertEqual(
            ollama.endpoint_identity("http://localhost:11434/"),
            ollama.endpoint_identity("http://LOCALHOST:11434"),
        )

    def test_unparseable_or_non_http_is_empty(self):
        for bad in ("", "ollama-host", "ftp://h", "http://", "http://h:notaport"):
            with self.subTest(host=bad):
                self.assertEqual(ollama.endpoint_identity(bad), "")


class TestModelResidentEstimate(unittest.TestCase):
    GIB = 1024**3

    def estimate(self, result) -> float | None:
        with mock.patch.object(ollama, "_ollama_tags", return_value=result):
            return ollama._model_resident_gb("http://h", MODEL)

    def test_size_plus_kv_overhead(self):
        entry = {"name": MODEL, "size": 3 * self.GIB}
        self.assertEqual(self.estimate({"models": [entry]}), 3 + ollama._KV_CACHE_OVERHEAD_GB)

    def test_unknown_when_size_missing_or_invalid(self):
        for bad in ({"name": MODEL}, {"name": MODEL, "size": 0}, {"name": MODEL, "size": True}):
            with self.subTest(entry=bad):
                self.assertIsNone(self.estimate({"models": [bad]}))

    def test_unknown_when_model_not_listed_or_body_malformed(self):
        self.assertIsNone(self.estimate({"models": [{"name": OTHER, "size": self.GIB}]}))
        self.assertIsNone(self.estimate({"models": "x"}))

    def test_unreachable_host_is_unknown_not_an_error(self):
        with mock.patch.object(ollama, "_ollama_tags", side_effect=ConnectionError("refused")):
            self.assertIsNone(ollama._model_resident_gb("http://h", MODEL))

    def test_each_expected_read_failure_is_unknown(self):
        for exc in (
            ValueError("bad url"),
            QwenTransientError("5xx"),
            http.client.BadStatusLine("x"),
        ):
            with self.subTest(exc=type(exc).__name__):
                with mock.patch.object(ollama, "_ollama_tags", side_effect=exc):
                    self.assertIsNone(ollama._model_resident_gb("http://h", MODEL))

    def test_programming_error_is_not_swallowed(self):
        """Fails if the handler is broad enough to hide a bug as an unknown size."""
        with mock.patch.object(ollama, "_ollama_tags", side_effect=AttributeError("bug")):
            with self.assertRaises(AttributeError):
                ollama._model_resident_gb("http://h", MODEL)


if __name__ == "__main__":
    unittest.main(verbosity=2)
