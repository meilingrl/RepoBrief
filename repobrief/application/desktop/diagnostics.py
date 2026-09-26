"""Safe, bounded diagnostics that may cross desktop process boundaries."""

from __future__ import annotations

import re

from repobrief.domain.errors import InputError

_TOKEN_PATTERN = re.compile(
    r"""(?ix)
    \b(?:authorization\s*:\s*(?:bearer|token|basic)\s+|
       (?:bearer|token|password|api[_-]?key|access[_-]?token|github[_-]?token)\s*[=:]\s*)
    [^\s,;]+|
    \b(?:gh[pousr]_[A-Za-z0-9_\-]+|github_pat_[A-Za-z0-9_\-]+)\b
    """
)
_ABSOLUTE_PATH_PATTERN = re.compile(r"(?<![:\w])/(?!/)[^\s,;:)\]}\"']+")
_MACHINE_PATTERN = re.compile(
    r"(?ix)\b(?:hostname|host|machine(?:[-_ ]?id)?|device(?:[-_ ]?id)?)"
    r"\s*[=:]\s*[^\s,;]+"
)


def safe_diagnostic(value: str | None) -> str | None:
    """Return a short explanation without credentials or local identifiers."""

    if value is None:
        return None
    if not isinstance(value, str):
        raise InputError("诊断信息必须是文本")
    redacted = _TOKEN_PATTERN.sub("[redacted]", value)
    redacted = _ABSOLUTE_PATH_PATTERN.sub("[redacted]", redacted)
    redacted = _MACHINE_PATTERN.sub("[redacted]", redacted)
    redacted = redacted.strip()[:500]
    return redacted or "[redacted]"
