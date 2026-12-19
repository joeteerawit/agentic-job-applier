"""Validate failure signaling behavior in source fetchers."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.fetchers.errors import FetchError
from src.fetchers.jobspy_fetcher import JobSpyFetcher


@pytest.mark.asyncio
async def test_jobspy_fetcher_raises_fetch_error_when_scrape_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify scrape failures bubble up as `FetchError`.

    Purpose:
        Ensure upstream JobSpy errors are exposed to the orchestrator failure
        accounting path.
    Args:
        monkeypatch: Pytest fixture used to force scrape failure.
    Output:
        Returns `None`; the test passes when `FetchError` is raised.
    """

    def raise_scrape_error() -> None:
        """Raise a deterministic scrape failure.

        Purpose:
            Trigger JobSpy failure handling in `fetch_jobs`.
        Args:
            None.
        Output:
            Raises `RuntimeError`.
        """

        raise RuntimeError("scrape failed")

    fetcher = JobSpyFetcher(
        site_name="indeed",
        search_term="software engineer",
        location="Remote",
        results_wanted=5,
    )
    monkeypatch.setattr(fetcher, "_scrape_sync", raise_scrape_error)

    with pytest.raises(FetchError):
        await fetcher.fetch_jobs()



@pytest.mark.asyncio
async def test_jobspy_fetcher_raises_fetch_error_when_board_is_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify a blocked board is a failure, not an empty success.

    Purpose:
        JobSpy reports a blocked board in the result's attrs instead of
        raising, and the crawl must still be counted as failed.
    Args:
        monkeypatch: Pytest fixture used to stub the scrape result.
    Output:
        Returns `None`; the test passes when `FetchError` is raised.
    """

    blocked = SimpleNamespace(
        empty=True, attrs={"errors": {"indeed": "response status code 429"}}
    )
    fetcher = JobSpyFetcher(site_name="indeed", search_term="software engineer")
    monkeypatch.setattr(fetcher, "_scrape_sync", lambda: blocked)

    with pytest.raises(FetchError, match="429"):
        await fetcher.fetch_jobs()
