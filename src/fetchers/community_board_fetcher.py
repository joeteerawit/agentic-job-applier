"""Fetch remote jobs from small community boards (Elixir, web3, Hacker News).

Each board is one public feed or page, so one fetcher with a parser per board
covers them all. Some boards label every remote job "Anywhere" even when the
company limits it to one country, so such labels are never stored as location.
"""

from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from email.utils import parsedate_to_datetime
from types import TracebackType

import httpx
from loguru import logger

from src.fetchers.base_fetcher import BaseFetcher
from src.models.job_posting import JobPosting

HN_SEARCH_URL = (
    "https://hn.algolia.com/api/v1/search_by_date"
    "?tags=story,author_whoishiring&query=hiring&hitsPerPage=5"
)
HN_ITEM_URL = "https://hn.algolia.com/api/v1/items/{id}"
WEB3_CAREER_URL = "https://web3.career"

_TECH_TITLE = re.compile(
    r"engineer|developer|devops|\bsre\b|programmer|architect", re.IGNORECASE
)
_REMOTE = re.compile(r"\bremote\b", re.IGNORECASE)


def _plain(text: str | None) -> str:
    """Turn an HTML fragment into one line of plain text.

    Purpose:
        Give the gate readable text it can quote from.
    Args:
        text: HTML or plain text, possibly missing.
    Output:
        Returns unescaped text without tags or repeated spaces.
    """

    without_tags = re.sub(r"<[^>]+>", " ", html.unescape(text or ""))
    return re.sub(r"\s+", " ", html.unescape(without_tags)).strip()


def _iso_date(value: str | None) -> str | None:
    """Convert an RSS date to ISO format.

    Purpose:
        Let the maximum-age filter read dates from RSS feeds.
    Args:
        value: RFC 822 date text, possibly missing.
    Output:
        Returns an ISO timestamp, or None when the date cannot be read.
    """

    try:
        return parsedate_to_datetime(value or "").isoformat()
    except ValueError:
        return None


def _rss_items(body: str) -> list[dict[str, str]]:
    """Read the items of an RSS feed.

    Purpose:
        Share RSS reading between the boards that publish feeds.
    Args:
        body: RSS document text.
    Output:
        Returns one tag-to-text mapping per item, without XML namespaces.
    """

    return [
        {child.tag.rpartition("}")[2]: (child.text or "").strip() for child in item}
        for item in ET.fromstring(body).iter("item")
    ]


def parse_elixir_jobs(body: str) -> list[JobPosting]:
    """Parse the elixirjobs.net feed.

    Purpose:
        Read the place and location lines that start each description.
    Args:
        body: RSS document text.
    Output:
        Returns one posting per offer.
    """

    jobs = []
    for item in _rss_items(body):
        text = _plain(item.get("description"))
        place = re.search(r"Job place: (\w+)", text)
        # Read the location from the HTML, where a tag marks where it ends.
        where = re.search(r"Job location:\s*([^<\n]+)", item.get("description", ""))
        location = html.unescape(where.group(1)).strip() if where else ""
        is_remote = place is not None and place.group(1) in ("Remote", "Both")
        if is_remote and not _REMOTE.search(location):
            location = f"Remote ({location})" if location else "Remote"
        # The feed has no company field; the offer link starts with its name.
        slug = item.get("link", "").rsplit("/", 1)[-1]
        title_slug = re.sub(r"[^a-z0-9]+", "-", _plain(item.get("title")).lower())
        company = slug.partition(f"-{title_slug.strip('-')}")[0]
        jobs.append(
            JobPosting(
                source="elixirjobs",
                source_url=item.get("link", ""),
                company=company.replace("-", " ").title() or "Unknown",
                title=_plain(item.get("title")),
                location=location,
                is_remote=is_remote,
                description=text,
                posted_date=_iso_date(item.get("pubDate")),
            )
        )
    return jobs


def parse_elixir_forum(body: str) -> list[JobPosting]:
    """Parse the Elixir Forum jobs category feed.

    Purpose:
        Split topic titles written as "Role - Company, Place".
    Args:
        body: RSS document text.
    Output:
        Returns one posting per topic that follows the title format.
    """

    jobs = []
    for item in _rss_items(body):
        title, _, rest = re.sub(r"\s[–—]\s", " - ", _plain(item.get("title"))).rpartition(
            " - "
        )
        # "Role - Company - Remote, USA" keeps the company before the last dash.
        if title and _REMOTE.match(rest):
            title, _, company = title.rpartition(" - ")
            location = rest
        else:
            company, _, location = rest.partition(", ")
        if not title or not company:
            continue
        jobs.append(
            JobPosting(
                source="elixir_forum",
                source_url=item.get("link", ""),
                company=company.strip(),
                title=title.strip(),
                location=location.strip(),
                description=_plain(item.get("description")),
                posted_date=_iso_date(item.get("pubDate")),
            )
        )
    return jobs


def parse_crypto_jobs_list(body: str) -> list[JobPosting]:
    """Parse the CryptoJobsList feed, keeping technical roles.

    Purpose:
        Collect web3 roles with the location the company gave.
    Args:
        body: RSS document text.
    Output:
        Returns one posting per technical role.
    """

    return [
        JobPosting(
            source="cryptojobslist",
            source_url=item.get("link", ""),
            company=_plain(item.get("creator")) or "Unknown",
            title=_plain(item.get("title")),
            location=_plain(item.get("location")),
            description=_plain(item.get("description")),
        )
        for item in _rss_items(body)
        if _TECH_TITLE.search(item.get("title", ""))
    ]


def parse_web3_career(body: str) -> list[JobPosting]:
    """Parse the JobPosting metadata embedded in a web3.career list page.

    Purpose:
        Read full descriptions without opening every job page.
    Args:
        body: HTML of a remote job list page.
    Output:
        Returns one posting per distinct company and title.
    """

    paths = re.findall(r"tableTurboRowClick\(event, '(/[^']+)'\)", body)
    jobs: dict[tuple[str, str], JobPosting] = {}
    for block in re.findall(r"application/ld\+json\"?>(.*?)</script>", body, re.DOTALL):
        try:
            data = json.loads(block, strict=False)
        except ValueError:
            continue
        if not isinstance(data, dict) or data.get("@type") != "JobPosting":
            continue
        title = _plain(data.get("title"))
        company = _plain((data.get("hiringOrganization") or {}).get("name"))
        # The metadata has no link, but list links start with the title.
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
        path = next((p for p in paths if p.startswith(f"/{slug}-")), None)
        if path is None or not _TECH_TITLE.search(title):
            continue
        # "Anywhere" is this board's default label, not proof.
        area = (data.get("applicantLocationRequirements") or {}).get("name")
        jobs.setdefault(
            (company, title),
            JobPosting(
                source="web3_career",
                source_url=f"{WEB3_CAREER_URL}{path}",
                company=company or "Unknown",
                title=title,
                location="Remote" if area in (None, "Anywhere") else f"Remote ({area})",
                is_remote=True,
                description=_plain(data.get("description")),
                posted_date=str(data.get("datePosted") or "")[:10] or None,
            ),
        )
    return list(jobs.values())


def parse_hn_hiring(body: str) -> list[JobPosting]:
    """Parse the comments of a Hacker News "Who is hiring?" thread.

    Purpose:
        Keep remote posts whose first line uses the "Company | Role" format.
    Args:
        body: JSON of the thread from the Algolia API.
    Output:
        Returns one posting per matching top-level comment.
    """

    jobs = []
    for comment in json.loads(body).get("children", []):
        raw = comment.get("text") or ""
        parts = [p.strip() for p in _plain(raw.split("<p>")[0]).split("|")]
        remote = [p for p in parts[1:] if _REMOTE.search(p)]
        if not parts[0] or not remote:
            continue
        roles = [p for p in parts[1:] if _TECH_TITLE.search(p)]
        jobs.append(
            JobPosting(
                source="hn_hiring",
                source_url=f"https://news.ycombinator.com/item?id={comment['id']}",
                company=parts[0][:100],
                title=(roles or ["Multiple roles"])[0][:150],
                location=", ".join(remote)[:150],
                is_remote=True,
                description=_plain(raw),
                posted_date=comment.get("created_at"),
            )
        )
    return jobs


BOARDS: dict[str, tuple[str, Callable[[str], list[JobPosting]]]] = {
    "elixirjobs": ("https://elixirjobs.net/rss", parse_elixir_jobs),
    "elixir_forum": (
        "https://forum.elixirforum.com/c/jobs-member-profiles/elixir-jobs/16.rss",
        parse_elixir_forum,
    ),
    "cryptojobslist": ("https://crypto.jobs/feed/rss", parse_crypto_jobs_list),
    "web3_career": (f"{WEB3_CAREER_URL}/engineer+remote-jobs", parse_web3_career),
    "hn_hiring": (HN_SEARCH_URL, parse_hn_hiring),
}


class CommunityBoardFetcher(BaseFetcher):
    """Fetch one community board by name."""

    def __init__(self, board: str) -> None:
        """Select the board to fetch.

        Purpose:
            Fail early when the config names an unknown board.
        Args:
            board: A key of `BOARDS`.
        Output:
            Returns `None`; raises `KeyError` for an unknown board.
        """
        self._board = board
        self._url, self._parse = BOARDS[board]
        self._client: httpx.AsyncClient | None = None
        super().__init__(config={"board": board})

    def get_source_name(self) -> str:
        """Return the board name.

        Purpose:
            Identify the board in stored jobs and crawl history.
        Args:
            None.
        Output:
            Returns the stable source identifier.
        """
        return self._board

    async def __aenter__(self) -> CommunityBoardFetcher:
        """Open the HTTP client.

        Purpose:
            Share one connection across the requests of a crawl.
        Args:
            None.
        Output:
            Returns this fetcher.
        """
        self._client = httpx.AsyncClient(timeout=30.0, follow_redirects=True)
        return self

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_val: BaseException | None,
        _exc_tb: TracebackType | None,
    ) -> None:
        """Close the HTTP client.

        Purpose:
            Release the connection when the crawl ends.
        Args:
            _exc_type: Exception type, if any.
            _exc_val: Exception, if any.
            _exc_tb: Traceback, if any.
        Output:
            Returns `None`.
        """
        if self._client:
            await self._client.aclose()
            self._client = None

    async def fetch_jobs(self) -> list[JobPosting]:
        """Download and parse the board.

        Purpose:
            Return the board's current jobs in the shared model.
        Args:
            None.
        Output:
            Returns the parsed postings; HTTP and format errors are raised so
            the crawl is recorded as failed.
        """
        if self._client is None:
            await self.__aenter__()
        body = await self._get(self._url)
        if self._board == "hn_hiring":
            # The search lists several monthly threads, newest first.
            thread = next(
                hit["objectID"]
                for hit in json.loads(body)["hits"]
                if "who is hiring" in hit["title"].lower()
            )
            body = await self._get(HN_ITEM_URL.format(id=thread))
        jobs = self._parse(body)
        logger.debug("Fetched {} jobs from {}", len(jobs), self._board)
        return jobs

    async def _get(self, url: str) -> str:
        """Download one URL as text.

        Purpose:
            Keep status checks in one place.
        Args:
            url: Address to download.
        Output:
            Returns the response body.
        """
        assert self._client is not None
        response = await self._client.get(url)
        response.raise_for_status()
        return response.text
