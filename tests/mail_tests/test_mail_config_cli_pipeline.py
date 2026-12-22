"""Import shim — split into test_config_cli_cache.py and test_config_cli_derive_*.py."""

from importlib import import_module

for _mod_name in (
    "tests.mail_tests.test_config_cli_cache",
    "tests.mail_tests.test_config_cli_derive_filters",
    "tests.mail_tests.test_config_cli_derive_labels",
    "tests.mail_tests.test_config_cli_derive_optimize_audit",
):
    _mod = import_module(_mod_name)
    for _name in getattr(_mod, "__all__", None) or (n for n in dir(_mod) if not n.startswith("_")):
        globals()[_name] = getattr(_mod, _name)
del _mod_name, _mod, _name

if __name__ == "__main__":
    import unittest

    unittest.main()
