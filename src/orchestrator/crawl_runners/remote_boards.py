"""Orchestrator entry point for the remote-only public job APIs.

Remotive, Himalayas, Working Nomads and the community boards publish slowly changing feeds and ask
clients to poll only a few times a day, so every board is throttled through
``crawl_history`` instead of being fetched on each discovery cycle.
"""

from __future__ import annotations

import time
from typing import Any

from loguru import logger

from src.database.db_manager import DatabaseManager
from src.fetchers.community_board_fetcher import CommunityBoardFetcher
from src.fetchers.himalayas_fetcher import HimalayasFetcher
from src.fetchers.remotive_fetcher import RemotiveFetcher
from src.fetchers.working_nomads_fetcher import WorkingNomadsFetcher
from src.filters.job_filter import JobFilter
from src.orchestrator.config_loader import normalize_positive_int
from src.orchestrator.insert_pipeline import (
    filter_by_title_patterns,
    resolve_insert_with_filters,
)
from src.utils.deduplicator import Deduplicator
from src.utils.logger import log_crawl_summary

DEFAULT_INTERVAL_HOURS = 6
REMOTIVE_MIN_INTERVAL_HOURS = 6  # Remotive allows at most four requests per day.


async def _crawled_recently(
    db: DatabaseManager, source: str, label: str, interval_hours: int
) -> bool:
    """Report whether a board query already ran inside the polling interval.

    Purpose:
        Keep the limit across restarts by reading stored crawl attempts.
    Args:
        db: Connected database manager.
        source: Crawl-history source name.
        label: Crawl-history company label for this query.
        interval_hours: Minimum hours between two crawls of the same query.
    Output:
        Returns True when the query must be skipped this cycle.
    """

    assert db.conn is not None
    cursor = await db.conn.execute(
        "SELECT 1 FROM crawl_history WHERE source = ? AND company = ? "
        "AND started_at > datetime('now', ?) LIMIT 1",
        (source, label, f"-{interval_hours} hours"),
    )
    return await cursor.fetchone() is not None


async def fetch_remote_board_jobs(
    config: dict[str, Any],
    db: DatabaseManager,
    deduplicator: Deduplicator,
    *,
    default_search_terms: list[str] | None = None,
    title_include_patterns: list[str] | None = None,
    job_filter: JobFilter | None = None,
) -> tuple[int, int, int, int]:
    """Fetch jobs from every remote-only board that is due for a crawl.

    Purpose:
        Give remote candidates worldwide listings beyond the US-centric boards.
    Args:
        config: The ``remote_boards:`` block from ``companies.yaml``.
        db: Connected database manager.
        deduplicator: Helper that drops jobs already in storage.
        default_search_terms: Profile search terms, used by Himalayas.
        title_include_patterns: Regex patterns a title must match to be kept.
        job_filter: Pre-gate filter instance.
    Output:
        Returns ``(total_discovered, total_new, sources_success,
        sources_failed)``.
    """

    insert_with_filters = resolve_insert_with_filters()
    interval_hours = normalize_positive_int(
        config.get("interval_hours"),
        field_name="interval_hours",
        source_name="remote_boards",
        default_value=DEFAULT_INTERVAL_HOURS,
    )
    country = str(config.get("country") or "").strip().upper() or None

    # Remotive and Working Nomads return their whole feed in one request, so
    # only Himalayas is expanded per search term.
    crawls: list[
        tuple[
            str,
            str,
            RemotiveFetcher
            | WorkingNomadsFetcher
            | HimalayasFetcher
            | CommunityBoardFetcher,
        ]
    ] = [
        ("remotive", "all", RemotiveFetcher()),
        ("working_nomads", "development", WorkingNomadsFetcher(category="development")),
    ]
    crawls += [
        ("himalayas", f"{term}@{country or 'any'}",
         HimalayasFetcher(search_term=term, country=country))
        for term in default_search_terms or []
    ]
    crawls += [
        (board, "all", CommunityBoardFetcher(board))
        for board in config.get("community_boards") or []
    ]

    discovered = new = succeeded = failed = 0
    for source, label, fetcher in crawls:
        wait_hours = (
            max(interval_hours, REMOTIVE_MIN_INTERVAL_HOURS)
            if source == "remotive"
            else interval_hours
        )
        if await _crawled_recently(db, source, label, wait_hours):
            logger.debug("Skipping {} '{}': crawled recently", source, label)
            continue

        counters = [0, 0, 0, 0]
        found = 0
        error: str | None = None
        start_time = time.time()
        crawl_id = await db.start_crawl(source, label)
        try:
            async with fetcher:
                jobs = await fetcher.fetch_jobs()
            if title_include_patterns:
                jobs = filter_by_title_patterns(jobs, title_include_patterns)
            found = len(jobs)
            await insert_with_filters(
                await deduplicator.filter_new_jobs(jobs),
                db=db, job_filter=job_filter, counters=counters,
            )
            succeeded += 1
        except Exception as exc:
            # One failing board must not stop the others.
            logger.error("Error fetching {} '{}': {}", source, label, exc)
            error = str(exc) or type(exc).__name__
            failed += 1

        inserted = counters[0] + counters[1]
        await db.complete_crawl(
            crawl_id=crawl_id, jobs_found=found, jobs_new=inserted, error=error,
        )
        log_crawl_summary(source, label, found, inserted, time.time() - start_time)
        discovered += found
        new += inserted

    return discovered, new, succeeded, failed
