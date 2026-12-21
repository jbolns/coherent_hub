"""Command-line interface entry point for Coherent Hub.

Routes CLI commands to their respective utility handlers.
"""

import argparse

from coherent_hub.kpi.schema import ensure_schema
from coherent_hub.kpi.sync import sync_spend_logs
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
    reconcile_parser.add_argument(
        "repo_path",
        type=str,
        help="Path to the target Git repository.",
    )
    reconcile_parser.add_argument(
        "--project",
        type=str,
        default=None,
        help="Project name to record (defaults to the repository directory name).",
    )

    subparsers.add_parser(
        "init-db",
        help="Create or update the Coherent Hub research schema.",
    )

    sync_parser = subparsers.add_parser(
        "sync-spend-logs",
        help="Synchronize successful LiteLLM spend-log records into research tables.",
    )
    sync_parser.add_argument(
        "--batch-size",
        type=int,
        default=None,
        help="Maximum spend-log rows processed per synchronization batch.",
    )

    args = parser.parse_args()

    if args.command == "reconcile":
        processed = reconcile_repo(args.repo_path, project=args.project)
        print(f"Reconciled {processed} commits.")
    elif args.command == "init-db":
        ensure_schema()
        print("Coherent Hub research schema is up to date.")
    elif args.command == "sync-spend-logs":
        inserted = sync_spend_logs(batch_size=args.batch_size)
        print(f"Synchronized {inserted} new gateway request events.")


if __name__ == "__main__":
    main()
