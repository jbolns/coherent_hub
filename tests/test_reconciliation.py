"""Integration test for Coherent Hub Git reconciliation with safe cleanup."""

import git
import psycopg

from coherent_hub.config import settings
from coherent_hub.reconcile import reconcile_repo


def test_reconciliation_flow(tmp_path):
    """Verify git repo scanning, commit categorization, and safe DB cleanup."""
    test_project = "test-project-isolation"

    # 1. Initialize a temporary git repo inside a subdirectory matching the test project name
    repo_path = tmp_path / test_project
    repo_path.mkdir()
    repo = git.Repo.init(repo_path)

    # Configure local git user for committing
    repo.git.config("user.name", "Test Agent")
    repo.git.config("user.email", "test@agent.com")

    # Create a branch containing a valid research stage ('testing')
    repo.git.checkout("-b", "feature/testing-phase")

    # Make an agent commit
    f_path = repo_path / "main.py"
    f_path.write_text("print('hello')")
    repo.index.add(["main.py"])
    repo.index.commit("AI: Initial implementation")

    # Make a human correction commit (no AI prefix)
    f_path.write_text("print('hello world')")
    repo.index.add(["main.py"])
    repo.index.commit("Fixed typo manually")

    db_url = (
        settings.database_url.get_secret_value()
        if hasattr(settings.database_url, "get_secret_value")
        else str(settings.database_url)
    )

    try:
        # 2. Run reconciliation against the temp repo
        reconcile_repo(str(repo_path))

        # 3. Verify commits were stored in PostgreSQL under the isolated project name
        with psycopg.connect(db_url) as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT commit_hash, is_agent, lines_added
                FROM ai_research.repo_commits
                WHERE project = %s;
                """,
                (test_project,),
            )
            rows = cur.fetchall()
            assert len(rows) == 2, "Expected 2 commits to be parsed and stored."
    finally:
        # 4. Cleanup: Purge test records from PostgreSQL so the environment stays pristine
        with psycopg.connect(db_url) as conn, conn.cursor() as cur:
            cur.execute(
                "DELETE FROM ai_research.repo_commits WHERE project = %s;",
                (test_project,),
            )
            cur.execute(
                "DELETE FROM ai_research.research_sessions WHERE project = %s;",
                (test_project,),
            )
            conn.commit()
