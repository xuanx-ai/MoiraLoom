"""Command-line entry point."""

import argparse
from importlib.metadata import version


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="moiraloom",
        description="MoiraLoom multi-agent simulation framework",
    )
    parser.add_argument(
        "--version", action="version", version=f"MoiraLoom {version('moiraloom')}"
    )
    parser.parse_args()
    parser.print_help()
