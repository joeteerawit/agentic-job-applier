"""Cover the remote-only boards: throttling, failure isolation, and parsing."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from src.database.db_manager import DatabaseManager
from src.fetchers.himalayas_fetcher import HimalayasFetcher
from src.fetchers.linkedin_fetcher import LinkedInFetcher
from src.fetchers.remotive_fetcher import RemotiveFetcher
from src.fetchers.working_nomads_fetcher import WorkingNomadsFetcher
from src.models.job_posting import JobPosting
from src.orchestrator.crawl_runners.remote_boards import fetch_remote_board_jobs
from src.utils.deduplicator import Deduplicator


def _himalayas_item(**overrides: Any) -> dict[str, object]:
    """Build one raw Himalayas job using the live API field names."""

    return {
        "title": "Backend Engineer",
        "companyName": "Acme",
        "guid": "https://himalayas.app/companies/acme/jobs/backend",
        "currency": "USD",
        "salaryPeriod": "annual",
        "locationRestrictions": [],
        **overrides,
    }


@pytest.mark.asyncio
async def test_boards_are_throttled_and_fail_independently(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A failing board does not stop others, and reruns skip recent crawls."""

    calls: list[str] = []

    async def remotive(_: RemotiveFetcher) -> list[JobPosting]:
        """Simulate an unreachable board."""
        calls.append("remotive")
        raise RuntimeError("down")

    async def nomads(_: WorkingNomadsFetcher) -> list[JobPosting]:
        """Return one job."""
        calls.append("nomads")
        return [
            JobPosting(
                source="working_nomads", source_url="https://e.com/1",
                company="Acme", title="Engineer", location="Anywhere",
            )
        ]

    async def himalayas(_: HimalayasFetcher) -> list[JobPosting]:
        """Return no jobs."""
        calls.append("himalayas")
        return []

    monkeypatch.setattr(RemotiveFetcher, "fetch_jobs", remotive)
    monkeypatch.setattr(WorkingNomadsFetcher, "fetch_jobs", nomads)
    monkeypatch.setattr(HimalayasFetcher, "fetch_jobs", himalayas)

    async with DatabaseManager(str(tmp_path / "t.db")) as db:
        await db.create_tables()
        dedup = Deduplicator(db)
        first = await fetch_remote_board_jobs(
            {"country": "TH"}, db, dedup, default_search_terms=["a", "b"]
        )
        second = await fetch_remote_board_jobs(
            {"country": "TH"}, db, dedup, default_search_terms=["a", "b"]
        )
        assert db.conn is not None
        await db.conn.execute(
            "UPDATE crawl_history SET started_at = datetime('now', '-2 hours')"
        )
        calls_before_hourly = len(calls)
        await fetch_remote_board_jobs(
            {"country": "TH", "interval_hours": 1}, db, dedup,
            default_search_terms=["a"],
        )

    assert first == (1, 1, 3, 1)
    assert second == (0, 0, 0, 0)
    assert calls[:calls_before_hourly] == [
        "remotive", "nomads", "himalayas", "himalayas",
    ]
    # Remotive allows four requests a day, however short the interval is.
    assert calls[calls_before_hourly:] == ["nomads", "himalayas"]


def test_himalayas_keeps_country_limits_and_annualizes_pay() -> None:
    """Country limits stay visible and hourly pay is compared as annual."""

    fetcher = HimalayasFetcher(country="TH")

    worldwide = fetcher._parse_job(
        _himalayas_item(salaryPeriod="hourly", minSalary=50, maxSalary=65)
    )
    assert worldwide is not None
    assert worldwide.location == "Remote (Worldwide)"
    assert worldwide.salary_max == 65 * 2080 * 100
    assert worldwide.is_remote is True

    limited = fetcher._parse_job(
        _himalayas_item(
            locationRestrictions=["United States"], currency="CAD", maxSalary=50
        )
    )
    assert limited is not None
    assert limited.location == "Remote (United States)"
    assert limited.salary_max is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("$75k - $95k", (7_500_000, 9_500_000)),
        ("$14 - $20/hour", (None, None)),
    ],
)
def test_remotive_ignores_non_annual_pay(
    text: str, expected: tuple[int | None, int | None]
) -> None:
    """Hourly pay must not be stored as a tiny annual salary."""

    assert RemotiveFetcher._parse_salary(text) == expected


def test_linkedin_remote_search_marks_jobs_remote() -> None:
    """Cards show a city only, so the remote search itself sets the flag."""

    card = (
        '<a href="https://www.linkedin.com/jobs/view/1"></a>'
        '<h3 class="base-search-card__title">Engineer</h3>'
        '<span class="job-search-card__location">Berlin</span>'
    )
    remote = LinkedInFetcher("x", work_type="remote")._parse_single_card(card)
    default = LinkedInFetcher("x")._parse_single_card(card)
    assert remote is not None and remote.is_remote is True
    assert default is not None and default.is_remote is False
