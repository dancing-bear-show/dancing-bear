import importlib
import os
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

from core.llm_builders import _DEFAULT_POLICIES_YAML, DomainLlmConfig, make_domain_llm_module

FALLBACK = "policies:\n  style:\n    - domain fallback marker\n"
DECOY = "policies:\n  style:\n    - decoy from cwd\n"


@contextmanager
def _chdir(path: str):
    prev = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(prev)


@contextmanager
def _temp_package(name: str, policies: str | None):
    """Importable temp package on sys.path, optionally with its own .llm/PR_POLICIES.yaml."""
    with tempfile.TemporaryDirectory() as root:
        pkg = Path(root) / name
        pkg.mkdir()
        (pkg / "__init__.py").write_text("")
        if policies is not None:
            (pkg / ".llm").mkdir()
            (pkg / ".llm" / "PR_POLICIES.yaml").write_text(policies, encoding="utf-8")
        sys.path.insert(0, root)
        importlib.invalidate_caches()
        try:
            yield
        finally:
            sys.path.remove(root)
            sys.modules.pop(name, None)
            importlib.invalidate_caches()


def _policies(package: str, fallback: str | None) -> str:
    config = make_domain_llm_module(
        DomainLlmConfig(
            app_id=package,
            app_title=package.title(),
            purpose="probe",
            agentic_module=f"{package}.agentic",
            policies_fallback=fallback,
        )
    )
    builder = config.policies
    if builder is None:
        raise TypeError("policies builder missing")
    return builder()


class TestDomainPolicies(unittest.TestCase):
    def test_cwd_llm_dir_does_not_leak_in(self):
        with tempfile.TemporaryDirectory() as cwd:
            (Path(cwd) / ".llm").mkdir()
            (Path(cwd) / ".llm" / "PR_POLICIES.yaml").write_text(DECOY, encoding="utf-8")
            with _chdir(cwd), _temp_package("pol_probe_a", None):
                out = _policies("pol_probe_a", FALLBACK)
        self.assertNotIn("decoy", out)
        self.assertEqual(out, FALLBACK)

    def test_real_domain_output_is_cwd_independent(self):
        from desk.llm_cli import CONFIG as LLM_CONFIG

        expected = LLM_CONFIG.policies()
        with tempfile.TemporaryDirectory() as cwd:
            (Path(cwd) / ".llm").mkdir()
            (Path(cwd) / ".llm" / "PR_POLICIES.yaml").write_text(DECOY, encoding="utf-8")
            with _chdir(cwd):
                self.assertEqual(LLM_CONFIG.policies(), expected)
        self.assertIn("Keep CLI idempotent; default to dry-run", expected)

    def test_package_without_own_file_uses_fallback(self):
        with _temp_package("pol_probe_b", None):
            self.assertEqual(_policies("pol_probe_b", FALLBACK), FALLBACK)

    def test_package_own_file_wins_over_fallback(self):
        own = "policies:\n  style:\n    - own file marker\n"
        with _temp_package("pol_probe_c", own):
            self.assertEqual(_policies("pol_probe_c", FALLBACK), own)

    def test_no_fallback_and_no_file_uses_default(self):
        with _temp_package("pol_probe_d", None):
            self.assertEqual(_policies("pol_probe_d", None), _DEFAULT_POLICIES_YAML)


if __name__ == "__main__":
    unittest.main()
