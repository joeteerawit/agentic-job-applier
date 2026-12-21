"""A review item closes once a later attempt replaces it or is submitted."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.database.db_manager import DatabaseManager

JOB_HASH = "c" * 40


async def _finish_run(db: DatabaseManager, outcome: str) -> None:
    """Insert one claimed apply run and finish it the way the worker does.

    Purpose:
        Drive the real write path without a browser.
    Args:
        db: Open database manager.
        outcome: `SUBMITTED` or `NEEDS_REVIEW`.
    Output:
        Returns `None` after the run, and any handoff, is stored.
    """

    conn = db._require_conn()
    cursor = await conn.execute(
        "INSERT INTO apply_runs (job_hash, review_run_id, status, claim_token) "
        "VALUES (?, 1, 'PENDING', 'token')",
        (JOB_HASH,),
    )
    run_id = int(cursor.lastrowid or 0)
    shared = dict.fromkeys(
        (
            "resume_pdf_path",
            "resume_source",
            "confidence_score",
            "confidence_report_json",
            "screenshot_path",
            "dom_snapshot_path",
            "unresolved_fields_json",
            "ats_platform",
            "page_url",
        )
    )
    await db.record_apply_success(
        run_id=run_id,
        claim_token="token",
        outcome=outcome,
        simplify_autofill_detected=None,
        **shared,
    )
    if outcome == "NEEDS_REVIEW":
        await db.record_apply_handoff(
            apply_run_id=run_id,
            job_hash=JOB_HASH,
            review_run_id=1,
            apply_outcome=outcome,
            **shared,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcomes", "handoffs", "job_status"),
    [
        (["SUBMITTED"], ["APPROVED"], "APPLIED"),
        (["NEEDS_REVIEW", "SUBMITTED"], ["REJECTED", "APPROVED"], "APPLIED"),
        (["NEEDS_REVIEW", "NEEDS_REVIEW"], ["REJECTED", "PENDING_REVIEW"], "QUALIFIED"),
    ],
)
async def test_later_attempt_closes_older_review_item(
    tmp_path: Path, outcomes: list[str], handoffs: list[str], job_status: str
) -> None:
    """Only the newest unsent attempt stays open, and a sent job is applied.

    Purpose:
        Guard the bug where submitted jobs still showed as awaiting review.
    Args:
        tmp_path: Pytest temporary directory.
        outcomes: Attempt outcomes in order.
        handoffs: Expected handoff statuses in order.
        job_status: Expected final job status.
    Output:
        Returns `None`; assertions carry the result.
    """

    async with DatabaseManager(str(tmp_path / "jobs.db")) as db:
        await db.create_tables()
        await db.migrate_apply_schema()
        conn = db._require_conn()
        await conn.execute(
            "INSERT INTO job_postings (job_hash, source, source_url, fetched_at, "
            "company, title, status) VALUES (?, 'test', 'https://example.com', "
            "CURRENT_TIMESTAMP, 'Acme', 'Engineer', 'QUALIFIED')",
            (JOB_HASH,),
        )
        for outcome in outcomes:
            await _finish_run(db, outcome)

        rows = await (
            await conn.execute("SELECT handoff_status FROM apply_handoffs ORDER BY id")
        ).fetchall()
        job = await (await conn.execute("SELECT status FROM job_postings")).fetchone()

    assert [row["handoff_status"] for row in rows] == handoffs
    assert job is not None
    assert job["status"] == job_status
