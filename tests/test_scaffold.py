"""Smoke tests for the initial package layout."""

import subprocess
import sys


def test_framework_imports():
    from moiraloom import cli, controllers, core

    assert all(module.__name__.startswith("moiraloom.") for module in (cli, controllers, core))


def test_installed_cli(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "moiraloom", "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "MoiraLoom" in result.stdout
    assert "--version" in result.stdout
