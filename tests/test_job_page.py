"""Verify reading pasted job links and finding jobs on employer boards."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from api import main as api_main
from src.agents.apply_worker.schemas import ApplyOutcome, ApplyRunResult
from src.database.db_manager import DatabaseManager
from src.fetchers import job_page
from src.models.job_posting import JobPosting
from src.workers import apply as apply_worker

TEXT = "Build reliable payment systems in Elixir with a small remote team. " * 6
EMPLOYER_URL = "https://job-boards.greenhouse.io/acme/jobs/42"
HIMALAYAS_URL = "https://himalayas.app/companies/acme/jobs/backend-engineer"
LINKEDIN_URL = "https://br.linkedin.com/jobs/view/backend-engineer-at-acme-4490379952"


def _posting(title: str = "Backend Engineer", text: str = TEXT) -> JobPosting:
    """Build one employer-board posting.

    Purpose:
        Share the board fixture between lookup, import and worker tests.
    Args:
        title: Posting title.
        text: Posting description.
    Output:
        Returns the posting.
    """

    return JobPosting(
        source="greenhouse_acme",
        source_url=EMPLOYER_URL,
        company="acme",
        title=title,
        location="Home based - Worldwide",
        description=text,
        raw_data={"id": 42, "company_name": "Acme"},
    )


def _use_board(
    monkeypatch: pytest.MonkeyPatch, postings: list[JobPosting] | httpx.HTTPError
) -> None:
    """Serve fixed postings for the Greenhouse board named `acme`.

    Purpose:
        Keep the tests off the network.
    Args:
        monkeypatch: Fixture used to replace the board download.
        postings: Postings to serve, or the error to raise.
    Output:
        Returns `None`.
    """

    async def fake(provider: str, board: str, company: str) -> list[JobPosting]:
        """Return the configured board.

        Purpose:
            Stand in for `_board_postings`.
        Args:
            provider: Board provider.
            board: Board identifier.
            company: Company name.
        Output:
            Returns the postings of the known board only.
        """

        if isinstance(postings, httpx.HTTPError):
            raise postings
        return postings if (provider, board) == ("greenhouse", "acme") else []

    monkeypatch.setattr(job_page, "_board_postings", fake)


@pytest.mark.parametrize(
    ("posting", "found"),
    [
        (_posting(), True),
        (_posting(text=f"&lt;p&gt;{TEXT}&lt;/p&gt;"), True),
        (_posting(title="Frontend Engineer"), False),
        (_posting(text="Sell tractors to farms across the region every day. " * 8), False),
    ],
)
def test_employer_posting_needs_same_title_and_text(
    monkeypatch: pytest.MonkeyPatch, posting: JobPosting, found: bool
) -> None:
    """Reject a board of another company that happens to share the name."""

    _use_board(monkeypatch, [posting])
    result = asyncio.run(
        job_page.find_employer_posting("Acme, Inc.", "Backend  engineer", f"<p>{TEXT}</p>")
    )
    assert (result is not None) is found


def test_job_page_prefers_structured_data_over_visible_text() -> None:
    """Read schema.org data, and refuse pages without a job description."""

    page = (
        "<title>Careers</title><script type='application/ld+json'>"
        '{"@graph":[{"@type":"JobPosting","title":"SRE","description":"<b>'
        + TEXT
        + '</b>","jobLocationType":"TELECOMMUTE","hiringOrganization":{"name":"Beta"},'
        '"applicantLocationRequirements":{"@type":"Country","name":"Thailand"}}]}'
        "</script>"
    )
    posting = job_page.parse_job_page("https://beta.example/jobs/1", page)
    assert (posting.company, posting.title) == ("Beta", "SRE")
    assert (posting.location, posting.is_remote) == ("Remote, Thailand", True)
    assert posting.description == TEXT.strip()

    with pytest.raises(job_page.PostingUnavailableError):
        job_page.parse_job_page("https://beta.example", "<title>x</title><body>Hi</body>")


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8000/api/settings/profile",
        "http://169.254.169.254/latest",
        "http://[::1]/",
        "file:///etc/passwd",
        "https://x.com/someone/status/1",
    ],
)
def test_private_and_unreadable_links_are_refused(url: str) -> None:
    """Never let a pasted link reach services on this machine."""

    with pytest.raises(job_page.PostingUnavailableError):
        asyncio.run(job_page.fetch_posting(url))


def test_import_reads_link_and_reuses_discovered_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Store the details behind a link once, and report unreadable links."""

    db_path = tmp_path / "jobs.db"
    monkeypatch.setattr(api_main, "resolve_database_path", lambda: db_path)
    _use_board(monkeypatch, [_posting()])
    client = TestClient(api_main.app)

    first = client.post("/api/jobs/import", json={"mode": "url", "url": EMPLOYER_URL}).json()
    again = client.post(
        "/api/jobs/import", json={"mode": "url", "url": f"{EMPLOYER_URL}?src=x"}
    ).json()
    item = client.get("/api/jobs").json()["items"][0]

    assert (item["company"], item["position"], item["source"]) == (
        "Acme",
        "Backend Engineer",
        "MANUAL_IMPORT",
    )
    assert (first["duplicate"], again["duplicate"]) == (False, True)
    assert again["job_hash"] == first["job_hash"]

    closed = client.post(
        "/api/jobs/import", json={"mode": "url", "url": EMPLOYER_URL.replace("42", "7")}
    )
    assert closed.status_code == 422
    assert closed.json()["code"] == "JOB_PAGE_UNREADABLE"


@pytest.mark.parametrize("listing_url", [HIMALAYAS_URL, LINKEDIN_URL])
@pytest.mark.parametrize(
    ("case", "opened", "run", "job_status"),
    [
        ("no AI allowed", [], ("SUCCESS", "NEEDS_REVIEW"), "QUALIFIED"),
        ("match", [EMPLOYER_URL], ("SUCCESS", "SUBMITTED"), "APPLIED"),
        ("no match", [], ("SUCCESS", "NEEDS_REVIEW"), "QUALIFIED"),
        ("already tracked", [], ("FAILED", None), "FILTERED"),
        ("board down", [], ("FAILED", "FAILED_NAVIGATION"), "QUALIFIED"),
    ],
)
def test_login_walled_job_is_applied_at_the_employer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    opened: list[str],
    run: tuple[str, str | None],
    job_status: str,
    listing_url: str,
) -> None:
    """Open only employer forms, never the login page, and never apply twice."""

    visited: list[str] = []

    async def fake_apply(**kwargs: object) -> ApplyRunResult:
        """Record the opened link.

        Purpose:
            Stand in for the browser.
        Args:
            **kwargs: Arguments of `apply_to_job`.
        Output:
            Returns a submitted result.
        """

        visited.append(str(kwargs["source_url"]))
        return ApplyRunResult(
            success=True, outcome=ApplyOutcome.SUBMITTED, page_url="done"
        )

    async def scenario() -> tuple[tuple[str, str | None], str, int]:
        """Run the worker once on one login-walled job.

        Purpose:
            Exercise the claim, the lookup and what gets stored.
        Args:
            None.
        Output:
            Returns the run's status and outcome, job status and handoff count.
        """

        async with DatabaseManager(str(tmp_path / "jobs.db")) as db:
            await db.create_tables()
            await db.migrate_review_schema()
            await db.migrate_apply_schema()
            assert db.conn is not None
            job = JobPosting(
                source="himalayas",
                source_url=listing_url,
                company="Acme",
                title="Backend Engineer",
                description=TEXT,
            )
            await db.insert_job(job.to_db_dict())
            if case == "already tracked":
                await db.insert_job(_posting().to_db_dict())
            pdf = tmp_path / "base.pdf"
            pdf.write_bytes(b"%PDF")
            await db.conn.execute(
                "UPDATE job_postings SET status = 'QUALIFIED' WHERE job_hash = ?",
                (job.job_hash,),
            )
            await db.conn.execute(
                "INSERT INTO review_runs (id, job_hash, tailor_run_id, status, verdict,"
                " selected_pdf_path, fallback_base_pdf_path, completed_at)"
                " VALUES (1, ?, 1, 'SUCCESS', 'BASE', ?, ?, datetime('now'))",
                (job.job_hash, str(pdf), str(pdf)),
            )
            await db.conn.commit()
            await apply_worker._apply_once(
                db=db,
                output_base_dir=tmp_path,
                cdp_url="http://localhost:1",
                max_retries=2,
                lease_seconds=60,
                backoff_seconds=5,
                backoff_multiplier=2,
                dry_run=False,
            )
            cursor = await db.conn.execute("SELECT status, outcome FROM apply_runs")
            run_row = await cursor.fetchone()
            stored = await db.get_job_by_hash(job.job_hash)
            cursor = await db.conn.execute("SELECT COUNT(*) FROM apply_handoffs")
            handoffs = await cursor.fetchone()
            assert run_row is not None and stored is not None and handoffs is not None
            return (run_row[0], run_row[1]), str(stored["status"]), int(handoffs[0])

    monkeypatch.setattr(apply_worker, "apply_to_job", fake_apply)
    if case == "no AI allowed":
        monkeypatch.setattr(apply_worker, "NO_AI_COMPANIES", frozenset({"acme"}))
    _use_board(
        monkeypatch,
        httpx.ConnectError("down")
        if case == "board down"
        else [] if case == "no match" else [_posting()],
    )

    run_result, status, handoffs = asyncio.run(scenario())

    assert visited == opened
    assert (run_result, status) == (run, job_status)
    # A submitted job keeps an approved handoff as its record.
    assert handoffs == (1 if case in {"match", "no match", "no AI allowed"} else 0)
