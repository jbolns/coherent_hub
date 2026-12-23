"""Passive Git history reconciliation for Coherent Hub."""

from datetime import datetime, timezone
from pathlib import Path

import psycopg
from git import GitCommandError, InvalidGitRepositoryError, NoSuchPathError, Repo

from coherent_hub.config import settings
from coherent_hub.kpi.schema import ensure_schema, schema_name
from coherent_hub.utils.sanitization import sanitize_slug

_EMPTY_TREE_HASH = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"

_UPSERT_SQL = """
INSERT INTO {schema}.repo_commits (
    project, branch_id, commit_hash, committed_at, is_agent,
    lines_added, lines_deleted
)
VALUES (%s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (project, branch_id, commit_hash) DO UPDATE SET
    committed_at = EXCLUDED.committed_at,
    is_agent = EXCLUDED.is_agent,
    lines_added = EXCLUDED.lines_added,
    lines_deleted = EXCLUDED.lines_deleted;
"""


def _is_agent_commit(commit) -> bool:
    """Return True when a commit message follows the passive AI prefix convention."""
    prefix = settings.ai_commit_prefix.strip().lower()
    message = (commit.message or "").strip().lower()
    return bool(prefix) and message.startswith(prefix)


def _ensure_aware(value: datetime | None) -> datetime | None:
    """Return a timezone-aware commit timestamp."""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _diff_stats(repo: Repo, commit) -> tuple[int, int]:
    """Return insertions and deletions introduced by a commit."""
    base = commit.parents[0].hexsha if commit.parents else _EMPTY_TREE_HASH
    try:
        output = repo.git.diff("--numstat", base, commit.hexsha)
    except GitCommandError:
        return 0, 0

    added = deleted = 0
    for line in output.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            added += int(parts[0]) if parts[0].isdigit() else 0
            deleted += int(parts[1]) if parts[1].isdigit() else 0
    return added, deleted


def _current_branch(repo: Repo) -> str:
    """Return the current branch name or detached HEAD marker."""
    try:
        if not repo.head.is_detached:
            return repo.active_branch.name
    except (TypeError, ValueError):
        pass
    return "HEAD"


def reconcile_repo(
    repo_path: str | Path,
    database_url: str | None = None,
    project: str | None = None,
) -> int:
    """Passively parse local Git history and upsert it into research tables.

    Args:
        repo_path (str | Path): Path to the local Git repository.
        database_url (str | None): Optional connection string overriding configured settings.
        project (str | None): Optional project name overriding the repository directory name.

    Returns:
        int: Number of commits processed from current branch history.

    """
    path = Path(repo_path).expanduser().resolve()
    raw_project = project if project is not None and str(project).strip() else path.name
    project_name = sanitize_slug(raw_project) or sanitize_slug(path.name) or "unknown-project"

    if project_name not in settings.participating_projects:
        return 0

    url = database_url or settings.resolved_database_url()
    ensure_schema(url)

    try:
        repo = Repo(path)
    except (InvalidGitRepositoryError, NoSuchPathError) as exc:
        raise ValueError(f"{path} is not a readable Git repository.") from exc

    branch = _current_branch(repo)
    if not repo.head.is_valid():
        # Unborn HEAD: the repository has no commits to reconcile yet.
        repo.close()
        return 0

    processed = 0
    schema = schema_name()
    upsert_sql = _UPSERT_SQL.format(schema=schema)

    try:
        with psycopg.connect(url) as conn, conn.transaction(), conn.cursor() as cur:
            for commit in repo.iter_commits(rev=branch):
                added, deleted = _diff_stats(repo, commit)
                cur.execute(
                    upsert_sql,
                    (
                        project_name,
                        branch,
                        commit.hexsha,
                        _ensure_aware(commit.committed_datetime),
                        _is_agent_commit(commit),
                        added,
                        deleted,
                    ),
                )
                processed += 1
    finally:
        repo.close()

    return processed
