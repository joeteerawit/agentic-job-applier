"""Fetch and normalize remote jobs from the Himalayas public API.

Himalayas provides a free, unauthenticated JSON API for remote jobs.
Docs: https://himalayas.app/api
"""

from __future__ import annotations

from types import TracebackType
from typing import Optional

import httpx
from loguru import logger

from src.fetchers.base_fetcher import BaseFetcher
from src.models.job_posting import JobPosting

API_URL = "https://himalayas.app/jobs/api/search"
MAX_PAGES = 3  # The API returns 20 jobs per page.
MAX_LISTED_COUNTRIES = 10
ANNUAL_MULTIPLIERS = {"annual": 1, "monthly": 12, "weekly": 52, "daily": 260, "hourly": 2080}


class HimalayasFetcher(BaseFetcher):
    """Fetch remote job postings from the Himalayas API.

    Attributes:
        _search_term: Optional keyword to search in job titles.
        _country: Optional ISO alpha-2 code; keeps jobs open to that country.
    """

    def __init__(
        self, *, search_term: str | None = None, country: str | None = None
    ) -> None:
        """Initialize the Himalayas fetcher.

        Args:
            search_term: Optional keyword filter for job titles.
            country: Optional ISO alpha-2 country the job must accept.
        """
        self._search_term = search_term
        self._country = country
        self._client: Optional[httpx.AsyncClient] = None
        super().__init__(config={"search": search_term, "country": country})

    def get_source_name(self) -> str:
        """Return the stable source identifier."""
        return "himalayas"

    async def __aenter__(self) -> HimalayasFetcher:
        """Create the shared HTTP client."""
        self._client = httpx.AsyncClient(timeout=30.0)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Close the HTTP client."""
        if self._client:
            await self._client.aclose()
            self._client = None

    async def fetch_jobs(self) -> list[JobPosting]:
        """Fetch remote jobs from the Himalayas API.

        Returns:
            A list of normalized JobPosting objects.
        """
        if not self._client:
            self._client = httpx.AsyncClient(timeout=30.0)

        params: dict[str, str] = {}
        if self._search_term:
            params["q"] = self._search_term
        if self._country:
            params["country"] = self._country

        jobs: list[object] = []
        for page in range(1, MAX_PAGES + 1):
            try:
                response = await self._client.get(
                    API_URL, params={**params, "page": str(page)}
                )
                response.raise_for_status()
                data = response.json()
            except httpx.HTTPStatusError as exc:
                logger.error("HTTP error from Himalayas: {}", exc)
                break
            except httpx.RequestError as exc:
                logger.error("Network error fetching Himalayas: {}", exc)
                raise

            page_jobs = data.get("jobs", []) if isinstance(data, dict) else None
            if not isinstance(page_jobs, list):
                logger.warning("Unexpected Himalayas response shape")
                break
            if not page_jobs:
                break
            jobs.extend(page_jobs)

        logger.debug("Fetched {} remote jobs from Himalayas", len(jobs))

        postings: list[JobPosting] = []
        for item in jobs:
            if not isinstance(item, dict):
                continue
            posting = self._parse_job(item)
            if posting:
                postings.append(posting)
        return postings

    def _parse_job(self, item: dict[str, object]) -> JobPosting | None:
        """Convert one Himalayas job into a normalized JobPosting.

        Args:
            item: Raw Himalayas job object.

        Returns:
            A JobPosting, or None if required fields are missing.
        """
        title = str(item.get("title", "")).strip()
        if not title:
            return None

        url = str(item.get("guid") or item.get("applicationLink") or "").strip()
        if not url:
            return None

        company = str(item.get("companyName", "Unknown")).strip()
        location = self._format_location(item.get("locationRestrictions"))
        description = str(item.get("description", "")).strip()
        posted_date = str(item.get("pubDate", "")).strip() or None

        salary_min = self._annual_usd_cents(item, "minSalary")
        salary_max = self._annual_usd_cents(item, "maxSalary")

        return JobPosting(
            source=self.get_source_name(),
            source_url=url,
            company=company,
            title=title,
            location=location,
            is_remote=True,
            description=description,
            salary_min=salary_min,
            salary_max=salary_max,
            salary_source="direct" if salary_min or salary_max else "not_listed",
            posted_date=posted_date,
            raw_data=dict(item),
        )

    def _format_location(self, restrictions: object) -> str:
        """Describe which countries a remote job accepts.

        Purpose:
            Keep country limits visible to the gate, which would otherwise
            read every posting as open worldwide.
        Args:
            restrictions: Raw ``locationRestrictions`` list from the API.
        Output:
            Returns a location label starting with "Remote".
        """

        countries = [str(c) for c in restrictions] if isinstance(restrictions, list) else []
        if not countries:
            return "Remote (Worldwide)"
        if len(countries) <= MAX_LISTED_COUNTRIES:
            return f"Remote ({', '.join(countries)})"
        # The country query guarantees the candidate's country is in the list.
        suffix = f", including {self._country}" if self._country else ""
        return f"Remote ({len(countries)} countries{suffix})"

    @staticmethod
    def _annual_usd_cents(item: dict[str, object], key: str) -> int | None:
        """Convert a salary field to annual USD cents.

        Purpose:
            The salary filter compares annual USD, so hourly rates must be
            scaled and other currencies left out instead of misread.
        Args:
            item: Raw Himalayas job object.
            key: Salary field name.
        Output:
            Returns annual cents, or None when the value cannot be compared.
        """

        multiplier = ANNUAL_MULTIPLIERS.get(str(item.get("salaryPeriod") or "annual"))
        if item.get(key) is None or multiplier is None or item.get("currency") != "USD":
            return None
        try:
            return int(float(str(item[key])) * multiplier * 100)
        except ValueError:
            return None
