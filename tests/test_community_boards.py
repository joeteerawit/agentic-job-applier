"""Cover the community boards and the on-site exemption."""

from __future__ import annotations

import json

import pytest

from src.fetchers.community_board_fetcher import (
    parse_crypto_jobs_list,
    parse_elixir_forum,
    parse_elixir_jobs,
    parse_hn_hiring,
    parse_web3_career,
)
from src.filters.job_filter import FilterAction, JobFilter
from src.models.job_posting import JobPosting


def _rss(**fields: str) -> str:
    """Build a one-item RSS feed."""

    tags = "".join(f"<{k}><![CDATA[{v}]]></{k}>" for k, v in fields.items())
    return f"<rss><channel><item>{tags}</item></channel></rss>"


def test_elixir_jobs_reads_place_company_and_date() -> None:
    """The company comes from the link and the place from the description."""

    (job,) = parse_elixir_jobs(
        _rss(
            title="Senior Elixir Engineer",
            link="https://elixirjobs.net/offers/big-co-senior-elixir-engineer-ab12",
            description="<font>Job place: Remote</font><br/>"
            "<font>Job location: Latin America\n</font> Build things",
            pubDate="03 Dec 2026 09:18:59 +0000",
        )
    )
    assert (job.company, job.location, job.is_remote) == (
        "Big Co", "Remote (Latin America)", True,
    )
    assert job.posted_date == "2026-12-03T09:18:59+00:00"


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Founding Engineer (Elixir) – FinCrew, Remote Worldwide",
         ("Founding Engineer (Elixir)", "FinCrew", "Remote Worldwide")),
        ("Senior Elixir Engineer - Vic.ai - Remote, USA",
         ("Senior Elixir Engineer", "Vic.ai", "Remote, USA")),
    ],
)
def test_elixir_forum_splits_title(title: str, expected: tuple[str, str, str]) -> None:
    """Both title styles used on the forum are understood."""

    (job,) = parse_elixir_forum(_rss(title=title, link="https://e.com/1"))
    assert (job.title, job.company, job.location) == expected


def test_crypto_jobs_list_keeps_only_technical_roles() -> None:
    """Non-technical roles never reach the paid gate."""

    feed = _rss(title="Credit Trader", link="https://e.com/1", location="Remote")
    assert parse_crypto_jobs_list(feed) == []
    (job,) = parse_crypto_jobs_list(
        _rss(title="Backend Engineer", link="https://e.com/2", location="Remote - USA")
    )
    assert (job.location, job.is_remote) == ("Remote - USA", True)


def test_web3_career_does_not_store_its_default_label() -> None:
    """The board's "Anywhere" must not count as worldwide evidence."""

    def _block(area: str) -> str:
        """Build the metadata of one job."""
        return '<script type="application/ld+json">' + json.dumps(
            {
                "@type": "JobPosting",
                "title": "Rust Engineer",
                "hiringOrganization": {"name": f"Co {area}"},
                "applicantLocationRequirements": {"name": area},
            }
        ) + "</script>"

    row = "<tr onclick=\"tableTurboRowClick(event, '/rust-engineer-co/7')\">"
    jobs = parse_web3_career(row + _block("Anywhere") + _block("Germany"))
    assert [job.location for job in jobs] == ["Remote", "Remote (Germany)"]
    assert jobs[0].source_url == "https://web3.career/rust-engineer-co/7"


def test_hn_keeps_only_remote_posts_in_header_format() -> None:
    """Replies and on-site posts are ignored."""

    texts = [
        "Acme | Backend Engineer | REMOTE (worldwide) | Full-time<p>Join &amp; build",
        "Local | Engineer | ONSITE<p>Not remote",
        "Is this still open?",
    ]
    thread = {"children": [{"id": i, "text": t} for i, t in enumerate(texts)]}
    (job,) = parse_hn_hiring(json.dumps(thread))
    assert (job.company, job.title, job.location) == (
        "Acme", "Backend Engineer", "REMOTE (worldwide)",
    )
    assert "Join & build" in job.description


@pytest.mark.parametrize(
    ("company", "expected"),
    [("Agoda", FilterAction.ACCEPT_NEW), ("Other", FilterAction.REJECT)],
)
def test_only_exempt_companies_may_be_on_site(
    company: str, expected: FilterAction
) -> None:
    """The exemption covers the listed company and nobody else."""

    job_filter = JobFilter(
        {"hard_filters": {"require_remote": True, "remote_exempt_companies": ["agoda"]}}
    )
    job = JobPosting(
        source="t", source_url="https://e.com/1", company=company,
        title="Engineer", location="Bangkok, Thailand",
    )
    assert job_filter.filter_job(job)[0] == expected


@pytest.mark.parametrize(
    ("location", "expected"),
    [("Home based - Worldwide", True), ("Global", True), ("Bangkok, Thailand", False)],
)
def test_worldwide_locations_count_as_remote(location: str, expected: bool) -> None:
    """Company boards often name the scope without the word "remote"."""

    job = JobPosting(
        source="t", source_url="https://e.com/1", company="A", title="T",
        location=location,
    )
    assert job.is_remote is expected
