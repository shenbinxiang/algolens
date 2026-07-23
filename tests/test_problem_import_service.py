"""Tests for contest-state checks before importing a problem statement."""

from __future__ import annotations

from typing import Literal

import pytest

from algolens.models import (
    CodeforcesContest,
    CodeforcesProblemReference,
    ImportedProblemStatement,
)
from algolens.review_service import (
    ReviewProblemImportError,
    ReviewProblemImportService,
)


class FakeContestClient:
    """Return one deterministic contest phase without external requests."""

    def __init__(self, phase: str) -> None:
        self.phase = phase

    def get_contest(self, contest_id: int) -> CodeforcesContest:
        return CodeforcesContest(
            id=contest_id,
            name="Synthetic contest",
            type="CF",
            phase=self.phase,
            durationSeconds=7200,
        )


class FakeStatementClient:
    """Record whether the HTML page was requested after the phase gate."""

    def __init__(self) -> None:
        self.references: list[CodeforcesProblemReference] = []

    def fetch(
        self,
        reference: CodeforcesProblemReference,
    ) -> ImportedProblemStatement:
        self.references.append(reference)
        return ImportedProblemStatement(
            contest_id=reference.contest_id,
            problem_index=reference.problem_index,
            source_url=reference.canonical_url,
            title="Synthetic Sum",
            statement_text="Synthetic statement\n\nInput\nTwo integers.\n\nOutput\nOne integer.",
            constraints_text="1 <= a, b <= 10",
            input_text="Two integers.",
            output_text="One integer.",
        )


def test_finished_public_contest_is_imported() -> None:
    """Only a FINISHED phase proceeds to the HTML client."""
    statement_client = FakeStatementClient()
    service = ReviewProblemImportService(
        FakeContestClient("FINISHED"),
        statement_client,
    )

    imported = service.import_from_url(
        "https://codeforces.com/contest/1/problem/A"
    )

    assert imported.problem_ref == "Codeforces 1A"
    assert len(statement_client.references) == 1


@pytest.mark.parametrize(
    "phase",
    ["BEFORE", "CODING", "PENDING_SYSTEM_TEST", "SYSTEM_TEST"],
)
def test_non_finished_contest_is_rejected_before_html_request(
    phase: Literal["BEFORE", "CODING", "PENDING_SYSTEM_TEST", "SYSTEM_TEST"],
) -> None:
    """No statement request occurs while a contest can still be active."""
    statement_client = FakeStatementClient()
    service = ReviewProblemImportService(
        FakeContestClient(phase),
        statement_client,
    )

    with pytest.raises(ReviewProblemImportError, match="比赛尚未结束"):
        service.import_from_url("https://codeforces.com/contest/1/problem/A")

    assert statement_client.references == []
