"""Verify the gate keeps only remote jobs open to the candidate's country."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src.agents.root_apply_decider.prompts import is_worldwide_evidence
from src.agents.root_apply_decider.schemas import ApplyDecision
from src.agents.root_apply_decider.unified_runtime import run_gate_with_provider

JOB = {
    "location": "Remote",
    "description": "<p>This role is remote and can be executed&nbsp;globally.</p>"
    "<p>Not for us: anywhere between the US East Coast and Europe.</p>",
}


@pytest.mark.parametrize(
    ("quote", "expected"),
    [
        ("This role is remote and can be executed globally.", True),
        ("Remote", False),  # says nothing about who may apply
        ("We hire from anywhere in the world", False),  # not in the posting
        (None, False),
    ],
)
def test_evidence_must_be_quoted_and_worldwide(quote: object, expected: bool) -> None:
    """Only a real quote naming a worldwide scope counts."""

    assert is_worldwide_evidence(quote, JOB) is expected


def test_country_list_including_candidate_counts() -> None:
    """Himalayas lists that include the configured country are accepted."""

    location = "Remote (107 countries, including TH)"
    assert is_worldwide_evidence(location, {"location": location})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("worldwide_only", "evidence", "expected"),
    [
        (True, "can be executed globally", ApplyDecision.APPLY),
        (True, "Remote", ApplyDecision.SKIP),
        (True, None, ApplyDecision.SKIP),
        (False, None, ApplyDecision.APPLY),
    ],
)
async def test_gate_overrules_apply_without_evidence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    worldwide_only: bool,
    evidence: str | None,
    expected: ApplyDecision,
) -> None:
    """The model's APPLY is not trusted without proof when the rule is on."""

    profile = tmp_path / "profile.yaml"
    flag = str(worldwide_only).lower()
    profile.write_text(
        "profile: {summary: Engineer}\n"
        f"apply_prefs: {{location_preferences: {{remote_worldwide_only: {flag}}}}}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("CANDIDATE_PROFILE_PATH", str(profile))
    prompts: list[str] = []

    class _Provider:
        """Provider that always answers APPLY."""

        async def complete(self, request: Any) -> Any:
            """Record the instruction and return a fixed decision."""
            prompts.append(request.messages[0].content)
            return SimpleNamespace(
                content=json.dumps({"decision": "APPLY", "location_evidence": evidence}),
                provider="openai",
                model="m",
                usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
                cost=SimpleNamespace(total_cost_usd=0.0),
            )

    outcome = await run_gate_with_provider(provider=_Provider(), job=JOB)  # type: ignore[arg-type]

    assert outcome.result.decision == expected
    assert ("location_evidence" in prompts[0]) is worldwide_only
