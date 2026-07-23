"""Tests for restricted public Codeforces problem-statement imports."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from algolens.problem_statement_client import (
    ProblemStatementClient,
    ProblemStatementParseError,
    ProblemStatementTransportError,
    ProblemStatementUnavailableError,
    ProblemStatementUrlError,
    parse_codeforces_problem_url,
)

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.mark.parametrize(
    ("url", "contest_id", "problem_index"),
    [
        ("https://codeforces.com/contest/1/problem/a", 1, "A"),
        ("https://www.codeforces.com/contest/123/problem/B2/", 123, "B2"),
        ("http://codeforces.com/problemset/problem/42/c", 42, "C"),
    ],
)
def test_parse_regular_problem_links(
    url: str,
    contest_id: int,
    problem_index: str,
) -> None:
    """Supported links become one canonical regular-contest reference."""
    reference = parse_codeforces_problem_url(url)

    assert reference.contest_id == contest_id
    assert reference.problem_index == problem_index
    assert reference.canonical_url == (
        f"https://codeforces.com/contest/{contest_id}/problem/{problem_index}"
    )


@pytest.mark.parametrize(
    "url",
    [
        "",
        "https://codeforces.com/gym/100001/problem/A",
        "https://codeforces.com/group/demo/contest/1/problem/A",
        "https://codeforces.com/contest/1/status",
        "https://codeforces.com/contest/not-a-number/problem/A",
        "https://codeforces.com/contest/1/problem/A/extra",
        "https://codeforces.com.evil.example/contest/1/problem/A",
        "ftp://codeforces.com/contest/1/problem/A",
    ],
)
def test_parse_rejects_non_public_or_ambiguous_links(url: str) -> None:
    """Gym, group, foreign-host, and non-problem paths never reach HTTP."""
    with pytest.raises(ProblemStatementUrlError):
        parse_codeforces_problem_url(url)


def _client(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    max_retries: int = 1,
) -> ProblemStatementClient:
    return ProblemStatementClient(
        transport=httpx.MockTransport(handler),
        max_retries=max_retries,
    )


def test_fetch_cleans_only_problem_statement_and_extracts_samples() -> None:
    """The parser excludes scripts/tutorials and returns editable review fields."""
    html = (FIXTURES / "cf_problem_finished.html").read_text(encoding="utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/contest/1/problem/A"
        assert request.url.params["locale"] == "en"
        return httpx.Response(
            200,
            text=html,
            headers={"content-type": "text/html; charset=UTF-8"},
        )

    reference = parse_codeforces_problem_url(
        "https://codeforces.com/problemset/problem/1/A"
    )
    with _client(handler) as client:
        imported = client.fetch(reference)

    assert imported.title == "Synthetic Sum"
    assert "Given two integers" in imported.statement_text
    assert "Input\nThe only line contains" in imported.statement_text
    assert "Output\nPrint one integer" in imported.statement_text
    assert imported.constraints_text == (
        "The only line contains two integers $1 \\le a,b \\le 10^9$."
    )
    assert [(sample.input_text, sample.output_text) for sample in imported.samples] == [
        ("2 3", "5"),
        ("10 20\n30 40", "30\n70"),
    ]
    assert "The samples are synthetic." in imported.statement_text
    assert "Tutorial must stay outside import" not in imported.statement_text
    assert "Ignore this injected text" not in imported.statement_text


def test_fetch_rejects_changed_or_incomplete_problem_markup() -> None:
    """Missing required sections fall back instead of creating partial context."""
    html = (FIXTURES / "cf_problem_malformed.html").read_text(encoding="utf-8")
    response = httpx.Response(
        200,
        text=html,
        headers={"content-type": "text/html"},
    )
    reference = parse_codeforces_problem_url(
        "https://codeforces.com/contest/1/problem/A"
    )

    with _client(lambda request: response) as client:
        with pytest.raises(ProblemStatementParseError, match="手动"):
            client.fetch(reference)


@pytest.mark.parametrize("status_code", [302, 403, 404])
def test_fetch_rejects_redirects_private_and_missing_pages(status_code: int) -> None:
    """Login redirects and inaccessible pages are never parsed as statements."""
    reference = parse_codeforces_problem_url(
        "https://codeforces.com/contest/1/problem/A"
    )
    response = httpx.Response(status_code, headers={"location": "/enter"})

    with _client(lambda request: response) as client:
        with pytest.raises(ProblemStatementUnavailableError, match="手动"):
            client.fetch(reference)


def test_fetch_timeout_retries_once_then_returns_safe_error() -> None:
    """A page timeout uses bounded retries and never leaks raw HTML."""
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ReadTimeout("synthetic timeout", request=request)

    reference = parse_codeforces_problem_url(
        "https://codeforces.com/contest/1/problem/A"
    )
    with _client(handler) as client:
        with pytest.raises(ProblemStatementTransportError, match="网络"):
            client.fetch(reference)

    assert attempts == 2
