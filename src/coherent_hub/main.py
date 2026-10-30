"""Command-line interface entry point for Coherent Hub.

Routes CLI commands to their respective utility handlers.
"""

import argparse

from coherent_hub.reconcile import reconcile_repo


def main():
    """Execute the command-line interface entry point for Coherent Hub.

    Parses command-line arguments and routes execution to the appropriate subcommand handler.
    """
    parser = argparse.ArgumentParser(
        description="Ambient telemetry and Git history reconciliation for Coherent Hub."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    reconcile_parser = subparsers.add_parser(
        "reconcile", help="Scan and reconcile a local Git repository."
    )
    reconcile_parser.add_argument("repo_path", type=str, help="Path to the target Git repository.")

    args = parser.parse_args()

    if args.command == "reconcile":
        reconcile_repo(args.repo_path)


if __name__ == "__main__":
    main()
