"""Shared fixtures for the phone cmd_merge test modules."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock

import yaml

__all__ = ["_CFG_625", "_LAYOUT", "_cfg_result", "_chdir", "_write_layout"]

_APPS = "apps"
_FOLDERS = "folders"
_NAME = "name"

# A minimal synthetic layout: dock + page-1 loose apps + page-2 folders
# including an "Other" dump folder and a loose page-2 app.
_LAYOUT = {
    "dock": ["com.dock.a", "com.dock.b"],
    "pages": [
        {_APPS: ["com.apple.mobilesafari", "com.apple.Preferences"], _FOLDERS: []},
        {
            _APPS: ["com.spothero.spothero"],
            _FOLDERS: [
                {_NAME: "Media", _APPS: ["com.netflix.Netflix"]},
                {_NAME: "Travel", _APPS: ["com.ubercab.UberClient"]},
                {_NAME: "Other", _APPS: ["com.chase", "com.burbn.instagram"]},
            ],
        },
    ],
}


def _write_layout(dir_path: Path, layout: dict | None = None) -> Path:
    """Write a layout YAML into dir_path and return its path."""
    p = dir_path / "ios.IconState.yaml"
    p.write_text(yaml.safe_dump(layout if layout is not None else _LAYOUT))
    return p


def _cfg_result(returncode: int, stdout: str = "", stderr: str = "") -> MagicMock:
    """Build a fake subprocess.CompletedProcess-like object."""
    m = MagicMock()
    m.returncode = returncode
    m.stdout = stdout
    m.stderr = stderr
    return m


# cfgutil's real "profile copied, awaiting tap" message (exit code is 1).
_CFG_625 = (
    "cfgutil: error: User interaction on the device is required to install "
    "this profile.\n(Domain: ConfigurationUtilityKit.error Code: 625)\n"
)


class _chdir:
    """Context manager to temporarily change the working directory."""

    def __init__(self, path: Path):
        self._path = str(path)
        self._prev = None

    def __enter__(self):
        self._prev = os.getcwd()
        os.chdir(self._path)
        return self

    def __exit__(self, *exc):
        os.chdir(self._prev)
        return False
