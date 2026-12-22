"""Integration test for Coherent Hub Git reconciliation with safe cleanup."""

import git
import psycopg

from coherent_hub.config import settings
from coherent_hub.kpi.schema import schema_name
from coherent_hub.reconcile import reconcile_repo

SCHEMA = schema_name()


def test_reconciliation_empty_repo(tmp_path, monkeypatch):
    """A repository with no commits (unborn HEAD) yields zero commits, not a crash."""
    test_project = "test-project-empty-repo"
    monkeypatch.setattr(
        settings,
        "participating_projects",
        [*settings.participating_projects, test_project],
    )
    repo_path = tmp_path / "empty-repo"
    repo_path.mkdir()
    repo = git.Repo.init(repo_path)
    try:
        assert reconcile_repo(str(repo_path), project=test_project) == 0
    finally:
        repo.close()


def test_reconciliation_flow(tmp_path, monkeypatch):
    """Verify git repo scanning, project override, commit categorization, and safe cleanup."""
    test_project = "test-project-isolation"
    monkeypatch.setattr(
        settings,
        "participating_projects",
        [*settings.participating_projects, test_project],
    )

    # 1. Initialize a temporary git repo in a differently named directory to exercise --project
    repo_path = tmp_path / "renamed-clone"
    repo_path.mkdir()
    repo = git.Repo.init(repo_path)

    # Configure local git user for committing
    repo.git.config("user.name", "Test Agent")
    repo.git.config("user.email", "test@agent.com")

    # Create a branch; stage comes from telemetry headers, never from the branch name
    repo.git.checkout("-b", "little-blue-car")

    # Make an agent commit
    f_path = repo_path / "main.py"
    f_path.write_text("print('hello')")
    repo.index.add(["main.py"])
    agent_commit = repo.index.commit("AI: Initial implementation")

    # Make a human correction commit (no AI prefix)
    f_path.write_text("print('hello world')")
    repo.index.add(["main.py"])
    human_commit = repo.index.commit("Fixed typo manually")

    commit_hashes = [agent_commit.hexsha, human_commit.hexsha]
    db_url = settings.resolved_database_url()

    try:
        # 2. Run reconciliation against the temp repo using an explicit project override
        processed = reconcile_repo(str(repo_path), project=test_project)
        assert processed == 2

        # 3. Verify commits were stored in PostgreSQL under the isolated project name
        with psycopg.connect(db_url) as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT commit_hash, branch_id, is_agent, lines_added
                FROM {SCHEMA}.repo_commits
                WHERE project = %s AND commit_hash = ANY(%s);
                """,  # noqa: S608
                (test_project, commit_hashes),
            )
            rows = cur.fetchall()
            assert len(rows) == 2, "Expected 2 commits to be parsed and stored."
            by_hash = {row[0]: row for row in rows}
            assert by_hash[agent_commit.hexsha][1:] == ("little-blue-car", True, 1)
            assert by_hash[human_commit.hexsha][1:] == ("little-blue-car", False, 1)
    finally:
        # 4. Cleanup: Purge only commits created by this test
        with psycopg.connect(db_url) as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                DELETE FROM {SCHEMA}.repo_commits
                WHERE project = %s AND commit_hash = ANY(%s);
                """,  # noqa: S608
                (test_project, commit_hashes),
            )
            conn.commit()
        repo.close()
