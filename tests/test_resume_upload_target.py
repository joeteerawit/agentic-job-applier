"""Verify the resume goes to the real resume field, not an autofill helper."""

from __future__ import annotations

import pytest

from src.agents.apply_worker.resume_upload import _try_direct_file_input


class _Locator:
    """Minimal locator recording which selector received the file."""

    def __init__(self, page: "_AshbyPage", selector: str) -> None:
        """Bind the locator to its page and selector."""
        self._page = page
        self._selector = selector
        self.first = self

    async def count(self) -> int:
        """Match the selectors an Ashby form satisfies."""
        return int(self._selector in self._page.matching)

    async def set_input_files(self, _path: str) -> None:
        """Record the upload target."""
        self._page.uploaded_to.append(self._selector)


class _AshbyPage:
    """Page with an autofill input first and the resume field second."""

    matching = ('input[type="file"]', 'input[type="file"][id*="resume" i]')

    def __init__(self) -> None:
        """Start with no uploads."""
        self.uploaded_to: list[str] = []

    def locator(self, selector: str) -> _Locator:
        """Return a locator for the selector."""
        return _Locator(self, selector)


@pytest.mark.asyncio
async def test_named_resume_field_wins_over_first_file_input() -> None:
    """The specific resume input is used even when another input comes first."""

    page = _AshbyPage()
    assert await _try_direct_file_input(page, "/tmp/resume.pdf")
    assert page.uploaded_to == ['input[type="file"][id*="resume" i]']
