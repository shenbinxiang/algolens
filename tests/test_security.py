"""Release security checks for tracked files and production Python code."""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
PRODUCTION_PYTHON_PATHS = (
    REPOSITORY_ROOT / "app.py",
    REPOSITORY_ROOT / "ui_common.py",
    *(REPOSITORY_ROOT / "app_pages").glob("*.py"),
    *(REPOSITORY_ROOT / "src" / "algolens").glob("*.py"),
)

SENSITIVE_PATH_PATTERN = re.compile(
    r"(?:^|/)(?:"
    r"\.env(?:\..+)?|"
    r"\.envrc|"
    r"\.streamlit/secrets\.toml|"
    r"data/exports/.+|"
    r"evals/results/.+|"
    r".+\.(?:db|sqlite|sqlite3)(?:-(?:wal|shm|journal))?|"
    r".+\.(?:pem|key)"
    r")$",
    re.IGNORECASE,
)
ALLOWED_SENSITIVE_EXAMPLES = {".env.example"}

SECRET_PATTERNS = {
    "private key": re.compile(
        rb"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"
    ),
    "OpenAI-compatible key": re.compile(rb"\bsk-[A-Za-z0-9_-]{20,}\b"),
    "GitHub token": re.compile(
        rb"\b(?:gh[opsur]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"
    ),
    "AWS access key": re.compile(rb"\bAKIA[0-9A-Z]{16}\b"),
    "Bearer token": re.compile(
        rb"\bAuthorization\s*[:=]\s*[\"']?Bearer\s+[A-Za-z0-9._~+/=-]{16,}",
        re.IGNORECASE,
    ),
}

DANGEROUS_MODULES = {"marshal", "pickle", "runpy", "subprocess"}
DANGEROUS_CALLS = {"compile", "eval", "exec"}
DANGEROUS_ATTRIBUTE_CALLS = {
    ("os", "popen"),
    ("os", "system"),
}


def _version_control_paths() -> tuple[Path, ...]:
    """Return tracked and unignored paths without reading ignored local data."""
    completed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=REPOSITORY_ROOT,
        check=True,
        capture_output=True,
    )
    return tuple(
        REPOSITORY_ROOT / path
        for path in completed.stdout.decode("utf-8").split("\0")
        if path
    )


def _relative(path: Path) -> str:
    """Return a stable repository-relative path for safe failure messages."""
    return path.relative_to(REPOSITORY_ROOT).as_posix()


def test_private_local_artifacts_cannot_be_added_by_default() -> None:
    """Credentials, databases, key files, code exports, and reports stay ignored."""
    sensitive_paths = [
        relative
        for path in _version_control_paths()
        if (relative := _relative(path)) not in ALLOWED_SENSITIVE_EXAMPLES
        and SENSITIVE_PATH_PATTERN.fullmatch(relative)
    ]

    assert sensitive_paths == [], (
        "Private local artifacts must not be tracked: "
        + ", ".join(sensitive_paths)
    )


def test_committable_files_contain_no_common_secret_formats() -> None:
    """Scan committable files for high-confidence secrets without printing values."""
    findings: list[str] = []
    for path in _version_control_paths():
        content = (
            str(path.readlink()).encode("utf-8")
            if path.is_symlink()
            else path.read_bytes()
        )
        for rule_name, pattern in SECRET_PATTERNS.items():
            if pattern.search(content):
                findings.append(f"{_relative(path)} ({rule_name})")

    assert findings == [], (
        "Possible credentials found; inspect these files locally: "
        + ", ".join(findings)
    )


def test_production_code_has_no_user_code_execution_primitives() -> None:
    """Keep arbitrary code execution and unsafe deserialization out of the app."""
    findings: list[str] = []
    for path in PRODUCTION_PYTHON_PATHS:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".", maxsplit=1)[0] in DANGEROUS_MODULES:
                        findings.append(
                            f"{_relative(path)}:{node.lineno} imports {alias.name}"
                        )
            elif isinstance(node, ast.ImportFrom):
                module = (node.module or "").split(".", maxsplit=1)[0]
                if module in DANGEROUS_MODULES:
                    findings.append(
                        f"{_relative(path)}:{node.lineno} imports {node.module}"
                    )
            elif isinstance(node, ast.Call):
                if (
                    isinstance(node.func, ast.Name)
                    and node.func.id in DANGEROUS_CALLS
                ):
                    findings.append(
                        f"{_relative(path)}:{node.lineno} calls {node.func.id}"
                    )
                elif (
                    isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and (node.func.value.id, node.func.attr)
                    in DANGEROUS_ATTRIBUTE_CALLS
                ):
                    findings.append(
                        f"{_relative(path)}:{node.lineno} calls "
                        f"{node.func.value.id}.{node.func.attr}"
                    )

    assert findings == [], (
        "Production code must not execute or deserialize user code: "
        + ", ".join(findings)
    )
