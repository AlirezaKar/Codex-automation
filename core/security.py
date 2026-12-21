import re

_PATTERNS = [
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~-]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]{16,})\b"), "[REDACTED]"),
    (re.compile(r'(?i)("(?:api[_-]?key|access[_-]?token|refresh[_-]?token|password|client[_-]?secret)"\s*:\s*")[^"\r\n]+'), r'\1[REDACTED]'),
]

def redact_secrets(value):
    text=str(value)
    for pattern,replacement in _PATTERNS:
        text=pattern.sub(replacement,text)
    return text
