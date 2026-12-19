"""Read one job posting from its link, or find it on the employer's own board.

Job aggregators hide the application form behind a login, and a pasted link
carries no description to screen. Both cases need the original posting, which
Greenhouse and Ashby publish through open APIs.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
from collections.abc import Iterator
from ipaddress import ip_address
from urllib.parse import urljoin, urlparse

import httpx
from rapidfuzz import fuzz

from src.fetchers.ashby_fetcher import AshbyFetcher
from src.fetchers.greenhouse_fetcher import GreenhouseFetcher
from src.models.job_posting import JobPosting

_GREENHOUSE_URL = re.compile(
    r"^https?://(?:job-)?boards(?:\.eu)?\.greenhouse\.io/([\w-]+)/jobs/(\d+)", re.I
)
_ASHBY_URL = re.compile(r"^https?://jobs\.ashbyhq\.com/([^/?#]+)/([0-9a-f-]{36})", re.I)
_COMPANY_SUFFIX = re.compile(r"\(.*?\)|,?\s+(?:inc|llc|ltd|limited|gmbh)\.?$", re.I)

# Real matches measured 85-100 and unrelated boards with a similar name 5-61.
_SAME_TEXT_SCORE = 80
_COMPARED_CHARS = 3000
_MAX_PAGE_BYTES = 3_000_000
_MAX_REDIRECTS = 5
_MIN_DESCRIPTION_CHARS = 200


class PostingUnavailableError(Exception):
    """The link cannot be turned into a job posting; the message says why."""


def plain_text(markup: str) -> str:
    """Turn HTML, including entity-escaped HTML, into single-spaced text.

    Purpose:
        Greenhouse escapes its HTML, so tags only appear after unescaping.
    Args:
        markup: HTML or plain text.
    Output:
        Returns the visible text.
    """

    text = re.sub(
        r"(?is)<(script|style|noscript)\b.*?</\1>|<[^>]+>", " ", html.unescape(markup)
    )
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def is_direct_application_url(url: str) -> bool:
    """Tell whether a link opens a form the finisher can fill in.

    Purpose:
        Only Greenhouse and Ashby links skip the employer-board lookup.
    Args:
        url: Job posting link.
    Output:
        Returns `True` for Greenhouse and Ashby posting links.
    """

    return bool(_GREENHOUSE_URL.match(url) or _ASHBY_URL.match(url))


async def _board_postings(provider: str, board: str, company: str) -> list[JobPosting]:
    """Fetch every open posting of one Greenhouse or Ashby board.

    Purpose:
        Reuse the discovery fetchers, so links match rows already stored.
    Args:
        provider: `greenhouse` or `ashby`.
        board: Board identifier from the URL.
        company: Company name to store on the postings.
    Output:
        Returns the postings, or an empty list when the board does not exist.
    """

    fetcher: GreenhouseFetcher | AshbyFetcher
    if provider == "greenhouse":
        fetcher = GreenhouseFetcher(company, board)
    else:
        fetcher = AshbyFetcher(company, board)
    async with fetcher:
        return await fetcher.fetch_jobs()


def _board_guesses(company: str) -> list[str]:
    """Guess the board identifiers a company is likely to use.

    Purpose:
        Aggregators give a company name but no board link.
    Args:
        company: Company display name.
    Output:
        Returns distinct guesses, most specific first.
    """

    words = re.findall(r"[a-z0-9]+", _COMPANY_SUFFIX.sub("", company.strip()).lower())
    if not words:
        return []
    return list(dict.fromkeys(["".join(words), "-".join(words), words[0]]))


async def find_employer_posting(
    company: str, title: str, description: str
) -> JobPosting | None:
    """Find an aggregator job on the employer's own Greenhouse or Ashby board.

    Purpose:
        Aggregators such as Himalayas ask for a login before applying. The
        title must be equal and the text nearly the same, because a guessed
        board can belong to another company with a similar name.
    Args:
        company: Company name from the aggregator.
        title: Job title from the aggregator.
        description: Job description from the aggregator.
    Output:
        Returns the employer's posting, or `None` when there is no match.
    Raises:
        httpx.HTTPError: When a board could not be checked; try again later.
    """

    wanted_title = re.sub(r"\W", "", title.lower())
    wanted_text = plain_text(description).lower()[:_COMPARED_CHARS]
    if not wanted_title or len(wanted_text) < _MIN_DESCRIPTION_CHARS:
        return None

    for board in _board_guesses(company):
        for provider in ("greenhouse", "ashby"):
            for posting in await _board_postings(provider, board, company):
                if re.sub(r"\W", "", posting.title.lower()) != wanted_title:
                    continue
                text = plain_text(posting.description).lower()[:_COMPARED_CHARS]
                if fuzz.token_set_ratio(wanted_text, text) >= _SAME_TEXT_SCORE:
                    return posting
    return None


async def _require_public_host(url: str) -> None:
    """Reject links that point into the local network.

    Purpose:
        The server opens links a user pasted, and redirects found on the way,
        so it must not reach services that only this machine can see.
    Args:
        url: Link about to be opened.
    Output:
        Returns `None` when every address of the host is public.
    Raises:
        PostingUnavailableError: When the link is not a public web address.
    """

    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise PostingUnavailableError("Use a full http(s) link to the job posting.")
    try:
        found = await asyncio.get_running_loop().getaddrinfo(parsed.hostname, None)
    except OSError as exc:
        raise PostingUnavailableError("That website address does not exist.") from exc
    if not all(ip_address(str(entry[4][0])).is_global for entry in found):
        raise PostingUnavailableError("That link does not point to a public website.")


async def _get_public_page(url: str) -> tuple[str, str]:
    """Download one public web page, checking every redirect.

    Purpose:
        Short links such as t.co only reveal the job site after a redirect.
    Args:
        url: Link to open.
    Output:
        Returns the final URL and the page HTML. The HTML is empty when the
        link leads to a Greenhouse or Ashby posting.
    Raises:
        PostingUnavailableError: When the page cannot be downloaded.
    """

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            for _ in range(_MAX_REDIRECTS + 1):
                if is_direct_application_url(url):
                    return url, ""
                if re.match(r"https?://(?:[\w-]+\.)?(?:x|twitter)\.com(?:/|$)", url, re.I):
                    raise PostingUnavailableError(
                        "Posts on X cannot be read. Paste the job link inside the post."
                    )
                await _require_public_host(url)
                async with client.stream("GET", url) as response:
                    if response.has_redirect_location:
                        url = urljoin(url, response.headers["location"])
                        continue
                    if response.status_code != httpx.codes.OK:
                        raise PostingUnavailableError(
                            f"The website answered with status {response.status_code}."
                        )
                    body = b""
                    async for chunk in response.aiter_bytes():
                        body += chunk
                        if len(body) > _MAX_PAGE_BYTES:
                            break
                    return url, body.decode(response.encoding or "utf-8", "replace")
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise PostingUnavailableError("The website could not be reached.") from exc
    raise PostingUnavailableError("The link redirects too many times.")


def _json_objects(value: object) -> Iterator[dict[str, object]]:
    """Yield every JSON object nested anywhere in a value.

    Purpose:
        Sites wrap their structured job data in lists or an `@graph`.
    Args:
        value: Parsed JSON value.
    Output:
        Yields each dictionary, outermost first.
    """

    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _json_objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from _json_objects(child)


def _names(value: object) -> str:
    """Join the place or company names found in structured job data.

    Purpose:
        The same field may hold text, one object or a list of objects.
    Args:
        value: Field value from a schema.org JobPosting.
    Output:
        Returns distinct names joined with commas.
    """

    if isinstance(value, str):
        return value.strip()
    keys = ("name", "addressLocality", "addressRegion", "addressCountry")
    found = [
        str(item[key]).strip()
        for item in _json_objects(value)
        for key in keys
        if isinstance(item.get(key), str)
    ]
    return ", ".join(dict.fromkeys(filter(None, found)))


def parse_job_page(url: str, page: str) -> JobPosting:
    """Build a posting from a job page's HTML.

    Purpose:
        Most job sites embed schema.org JobPosting data for search engines;
        the visible text is the fallback.
    Args:
        url: Final page URL.
        page: Page HTML.
    Output:
        Returns the posting with source `manual_import`.
    Raises:
        PostingUnavailableError: When the page holds no readable job text.
    """

    for block in re.findall(
        r"(?is)<script[^>]+application/ld\+json[^>]*>(.*?)</script>", page
    ):
        try:
            data = json.loads(block, strict=False)
        except ValueError:
            continue
        for item in _json_objects(data):
            kind = item.get("@type")
            if kind != "JobPosting" and not (
                isinstance(kind, list) and "JobPosting" in kind
            ):
                continue
            remote = item.get("jobLocationType") == "TELECOMMUTE"
            places = _names(
                item.get("applicantLocationRequirements")
                if remote
                else item.get("jobLocation")
            )
            title = plain_text(str(item.get("title") or ""))
            description = plain_text(str(item.get("description") or ""))
            if title and len(description) >= _MIN_DESCRIPTION_CHARS:
                return JobPosting(
                    source="manual_import",
                    source_url=url,
                    company=_names(item.get("hiringOrganization")) or "Unknown",
                    title=title,
                    location=", ".join(filter(None, ["Remote" if remote else "", places])),
                    description=description,
                )

    heading = re.search(r"(?is)<title[^>]*>(.*?)</title>", page)
    body = re.search(r"(?is)<body\b.*", page)
    description = plain_text(body.group(0) if body else page)
    if heading is None or len(description) < _MIN_DESCRIPTION_CHARS:
        raise PostingUnavailableError("No job description could be read from that page.")
    return JobPosting(
        source="manual_import",
        source_url=url,
        company=urlparse(url).hostname or "Unknown",
        title=plain_text(heading.group(1)),
        description=description,
    )


async def fetch_posting(url: str) -> JobPosting:
    """Read the job posting behind a pasted link.

    Purpose:
        Give imported jobs the details that screening needs.
    Args:
        url: Link to a job posting; short links are followed.
    Output:
        Returns the posting with source `manual_import`.
    Raises:
        PostingUnavailableError: When the link holds no readable job.
    """

    url, page = await _get_public_page(url.strip())
    if page:
        return parse_job_page(url, page)

    provider = "greenhouse"
    match = _GREENHOUSE_URL.match(url)
    if match is None:
        provider = "ashby"
        match = _ASHBY_URL.match(url)
    if match is None:
        raise PostingUnavailableError("The website sent an empty page.")
    board, job_id = match.groups()
    try:
        postings = await _board_postings(provider, board, board)
    except httpx.HTTPError as exc:
        raise PostingUnavailableError("The job board could not be reached.") from exc
    for posting in postings:
        if str(posting.raw_data.get("id")).lower() == job_id.lower():
            return posting.model_copy(
                update={
                    "source": "manual_import",
                    "company": str(posting.raw_data.get("company_name") or board),
                    "description": plain_text(posting.description),
                }
            )
    raise PostingUnavailableError("This job is no longer open on the company's board.")
