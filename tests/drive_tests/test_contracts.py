"""Shared CLIApp and agentic contracts for drive."""

from __future__ import annotations

import unittest

from tests.agentic_builder_contract import AgenticBuilderContractMixin
from tests.agentic_cli_contract import AgenticCLIContractMixin
from tests.cli_no_subcommand_contract import NoSubcommandContractMixin
from tests.cli_separator_contract import SeparatorContractMixin


class TestDriveSeparator(SeparatorContractMixin, unittest.TestCase):
    """``main(["--", "--agentic"])`` must equal ``main(["--agentic"])``."""

    MODULE_PATH = "drive.cli"
    APP_ID = "drive"


class TestDriveNoSubcommand(NoSubcommandContractMixin, unittest.TestCase):
    """Framework default: print help to stdout, exit 0."""

    MODULE_PATH = "drive.cli"
    EXPECTED_RC = 0
    EXPECTED_STREAM = "stdout"


class TestDriveAgenticBuilder(AgenticBuilderContractMixin, unittest.TestCase):
    MODULE_PATH = "drive.agentic"
    APP_ID = "drive"


class TestDriveAgenticCLI(AgenticCLIContractMixin, unittest.TestCase):
    MODULE_PATH = "drive.cli"
    APP_ID = "drive"


if __name__ == "__main__":
    unittest.main()
