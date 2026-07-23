"""Restricted fetching and cleaning of finished public Codeforces statements."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import TypeAlias
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError

from algolens.models import (
    CodeforcesProblemReference,
    ImportedProblemStatement,
    ProblemSample,
)


class ProblemStatementClientError(RuntimeError):
    """Base class for safe, user-actionable statement import failures."""


class ProblemStatementUrlError(ProblemStatementClientError):
    """Raised when a URL is not a supported public regular problem link."""


class ProblemStatementTransportError(ProblemStatementClientError):
    """Raised after bounded page-network retries are exhausted."""


class ProblemStatementUnavailableError(ProblemStatementClientError):
    """Raised for redirects, private pages, or missing public statements."""


class ProblemStatementParseError(ProblemStatementClientError):
    """Raised when changed or unsafe markup cannot form a complete statement."""


_REGULAR_PROBLEM_PATHS = (
    re.compile(r"^/contest/(?P<contest_id>[1-9]\d*)/problem/(?P<index>[A-Za-z][A-Za-z0-9]*)/?$"),
    re.compile(r"^/problemset/problem/(?P<contest_id>[1-9]\d*)/(?P<index>[A-Za-z][A-Za-z0-9]*)/?$"),
)
_ALLOWED_HOSTS = {"codeforces.com", "www.codeforces.com"}
_MAX_HTML_BYTES = 2_000_000
_BLOCK_TAGS = {"div", "p", "li", "section", "table", "tr"}
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "wbr"}


def parse_codeforces_problem_url(url: str) -> CodeforcesProblemReference:
    """Parse only ordinary Codeforces contest/problemset problem URLs."""
    clean_url = url.strip()
    if not clean_url:
        raise ProblemStatementUrlError(
            "Codeforces 题目链接不能为空，请粘贴后重试。"
        )
    try:
        parsed = urlsplit(clean_url)
        port = parsed.port
    except ValueError as exc:
        raise ProblemStatementUrlError(
            "Codeforces 题目链接格式无效，请检查后重试。"
        ) from exc
    if (
        parsed.scheme not in {"http", "https"}
        or (parsed.hostname or "").casefold() not in _ALLOWED_HOSTS
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 80, 443}
    ):
        raise ProblemStatementUrlError(
            "只支持 codeforces.com 的普通公开比赛题目链接。"
        )
    for pattern in _REGULAR_PROBLEM_PATHS:
        matched = pattern.fullmatch(parsed.path)
        if matched is not None:
            return CodeforcesProblemReference(
                contest_id=int(matched.group("contest_id")),
                problem_index=matched.group("index").upper(),
            )
    raise ProblemStatementUrlError(
        "仅支持普通 contest/problemset 题目链接；Gym、私有比赛和小组题目请手动填写。"
    )


@dataclass
class _HtmlNode:
    """Small internal HTML tree sufficient for the statement container."""

    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[_HtmlNode | str] = field(default_factory=list)

    @property
    def classes(self) -> set[str]:
        return set(self.attrs.get("class", "").split())


_HtmlChild: TypeAlias = _HtmlNode | str


class _TreeParser(HTMLParser):
    """Build a minimal forgiving tree without executing page content."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _HtmlNode("document")
        self._stack = [self.root]

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        node = _HtmlNode(
            tag.casefold(),
            {name.casefold(): value or "" for name, value in attrs},
        )
        self._stack[-1].children.append(node)
        if node.tag not in _VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        self.handle_starttag(tag, attrs)
        if self._stack[-1].tag == tag.casefold():
            self._stack.pop()

    def handle_endtag(self, tag: str) -> None:
        normalized = tag.casefold()
        for index in range(len(self._stack) - 1, 0, -1):
            if self._stack[index].tag == normalized:
                del self._stack[index:]
                return

    def handle_data(self, data: str) -> None:
        self._stack[-1].children.append(data)


class ProblemStatementClient:
    """Fetch canonical CF problem pages with bounded retries and strict parsing."""

    def __init__(
        self,
        base_url: str = "https://codeforces.com",
        *,
        timeout_seconds: float = 10.0,
        max_retries: int = 1,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if max_retries < 0:
            raise ValueError("max_retries must not be negative")
        self._max_attempts = max_retries + 1
        self._http = httpx.Client(
            base_url=f"{base_url.rstrip('/')}/",
            timeout=timeout_seconds,
            transport=transport,
            follow_redirects=False,
            headers={
                "Accept": "text/html",
                "User-Agent": "AlgoLens/0.1",
            },
        )

    def __enter__(self) -> ProblemStatementClient:
        """Return this client for use as a context manager."""
        return self

    def __exit__(self, *_: object) -> None:
        """Close the underlying HTTP connection pool."""
        self.close()

    def close(self) -> None:
        """Close the underlying HTTP connection pool."""
        self._http.close()

    def fetch(
        self,
        reference: CodeforcesProblemReference,
    ) -> ImportedProblemStatement:
        """Fetch and clean one already phase-validated public statement."""
        path = f"contest/{reference.contest_id}/problem/{reference.problem_index}"
        response = self._request(path)
        content_type = response.headers.get("content-type", "").casefold()
        if not content_type.startswith("text/html"):
            raise ProblemStatementParseError(
                "Codeforces 返回的不是题面页面，请改为手动填写。"
            )
        if len(response.content) > _MAX_HTML_BYTES:
            raise ProblemStatementParseError(
                "Codeforces 题面页面过大，已停止导入，请改为手动填写。"
            )
        return _parse_statement_html(response.text, reference)

    def _request(self, path: str) -> httpx.Response:
        for attempt in range(1, self._max_attempts + 1):
            try:
                response = self._http.get(path, params={"locale": "en"})
            except (httpx.TimeoutException, httpx.RequestError) as exc:
                if attempt < self._max_attempts:
                    continue
                raise ProblemStatementTransportError(
                    "获取 Codeforces 题面时网络失败，请重试或手动填写。"
                ) from exc
            if response.status_code == 429 or response.status_code >= 500:
                if attempt < self._max_attempts:
                    continue
                raise ProblemStatementTransportError(
                    "Codeforces 题面服务暂时不可用，请稍后重试或手动填写。"
                )
            if response.status_code != 200:
                raise ProblemStatementUnavailableError(
                    "该题面不可公开访问，可能是私有、Gym 或链接失效，"
                    "请改为手动填写。"
                )
            return response
        raise AssertionError("statement request retry loop exited unexpectedly")


def _parse_statement_html(
    html: str,
    reference: CodeforcesProblemReference,
) -> ImportedProblemStatement:
    parser = _TreeParser()
    parser.feed(html)
    statement = _find_first_by_class(parser.root, "problem-statement")
    if statement is None:
        raise ProblemStatementParseError(
            "未找到 Codeforces 题面区域，页面结构可能已变化，请手动填写。"
        )

    title_node = _find_first_by_class(statement, "title")
    input_node = _find_first_by_class(statement, "input-specification")
    output_node = _find_first_by_class(statement, "output-specification")
    if title_node is None or input_node is None or output_node is None:
        raise ProblemStatementParseError(
            "Codeforces 题面结构不完整，请改为手动填写。"
        )

    raw_title = _clean_text(title_node)
    title = re.sub(r"^[A-Za-z0-9]+[.)]\s*", "", raw_title).strip()
    description_parts: list[str] = []
    excluded_classes = {
        "header",
        "input-specification",
        "output-specification",
        "sample-tests",
        "note",
    }
    for child in statement.children:
        if not isinstance(child, _HtmlNode):
            continue
        if child.classes & excluded_classes:
            continue
        text = _clean_text(child)
        if text:
            description_parts.append(text)
    description = "\n\n".join(description_parts)
    input_text = _section_text(input_node)
    output_text = _section_text(output_node)
    if not title or not description or not input_text or not output_text:
        raise ProblemStatementParseError(
            "Codeforces 题面缺少必要内容，请改为手动填写。"
        )

    samples = _extract_samples(statement)
    note_node = _find_first_by_class(statement, "note")
    note_text = _section_text(note_node) if note_node is not None else ""
    parts = [
        title,
        description,
        f"Input\n{input_text}",
        f"Output\n{output_text}",
    ]
    if samples:
        sample_parts = []
        for number, sample in enumerate(samples, start=1):
            sample_parts.append(
                f"Sample {number} Input\n{sample.input_text}\n"
                f"Sample {number} Output\n{sample.output_text}"
            )
        parts.append("Examples\n" + "\n\n".join(sample_parts))
    if note_text:
        parts.append(f"Note\n{note_text}")

    try:
        return ImportedProblemStatement(
            contest_id=reference.contest_id,
            problem_index=reference.problem_index,
            source_url=reference.canonical_url,
            title=title,
            statement_text="\n\n".join(parts),
            constraints_text=input_text,
            input_text=input_text,
            output_text=output_text,
            samples=samples,
        )
    except ValidationError as exc:
        raise ProblemStatementParseError(
            "Codeforces 题面内容超出本地复盘限制，请改为手动填写。"
        ) from exc


def _find_first_by_class(node: _HtmlNode, class_name: str) -> _HtmlNode | None:
    if class_name in node.classes:
        return node
    for child in node.children:
        if isinstance(child, _HtmlNode):
            found = _find_first_by_class(child, class_name)
            if found is not None:
                return found
    return None


def _find_all_by_class(node: _HtmlNode, class_name: str) -> list[_HtmlNode]:
    found = [node] if class_name in node.classes else []
    for child in node.children:
        if isinstance(child, _HtmlNode):
            found.extend(_find_all_by_class(child, class_name))
    return found


def _find_first_tag(node: _HtmlNode, tag: str) -> _HtmlNode | None:
    if node.tag == tag:
        return node
    for child in node.children:
        if isinstance(child, _HtmlNode):
            found = _find_first_tag(child, tag)
            if found is not None:
                return found
    return None


def _raw_text(child: _HtmlChild) -> str:
    if isinstance(child, str):
        return child
    if child.tag in {"script", "style"}:
        return ""
    if child.tag == "br":
        return "\n"
    text = "".join(_raw_text(grandchild) for grandchild in child.children)
    if child.tag in _BLOCK_TAGS:
        return f"\n{text}\n"
    return text


def _clean_text(node: _HtmlNode) -> str:
    text = _raw_text(node).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def _section_text(node: _HtmlNode) -> str:
    parts = []
    for child in node.children:
        if isinstance(child, _HtmlNode) and "section-title" in child.classes:
            continue
        text = _clean_text(child) if isinstance(child, _HtmlNode) else child.strip()
        if text:
            parts.append(text)
    return "\n\n".join(parts)


def _pre_text(node: _HtmlNode) -> str:
    text = _raw_text(node).replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.strip().splitlines()]
    return "\n".join(lines).strip()


def _extract_samples(statement: _HtmlNode) -> tuple[ProblemSample, ...]:
    sample_container = _find_first_by_class(statement, "sample-tests")
    if sample_container is None:
        return ()
    inputs = _find_all_by_class(sample_container, "input")
    outputs = _find_all_by_class(sample_container, "output")
    if len(inputs) != len(outputs):
        raise ProblemStatementParseError(
            "Codeforces 样例结构不完整，请改为手动填写。"
        )
    samples: list[ProblemSample] = []
    for input_node, output_node in zip(inputs, outputs, strict=True):
        input_pre = _find_first_tag(input_node, "pre")
        output_pre = _find_first_tag(output_node, "pre")
        if input_pre is None or output_pre is None:
            raise ProblemStatementParseError(
                "Codeforces 样例内容缺失，请改为手动填写。"
            )
        try:
            samples.append(
                ProblemSample(
                    input_text=_pre_text(input_pre),
                    output_text=_pre_text(output_pre),
                )
            )
        except ValidationError as exc:
            raise ProblemStatementParseError(
                "Codeforces 样例内容无效，请改为手动填写。"
            ) from exc
    return tuple(samples)
