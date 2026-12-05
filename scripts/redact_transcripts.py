"""Copy Claude Code session transcripts into evidence/transcripts/, redacted.

Removes hidden reasoning blocks (README: no chain-of-thought) and their signatures, and masks e-mail addresses,
GitHub/API tokens, bearer headers and Slack webhook URLs in every string. Usage:
    python scripts/redact_transcripts.py <session.jsonl> [...]
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "evidence" / "transcripts"
PATTERNS = [
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[REDACTED_EMAIL]"),
    (re.compile(r"https://hooks\.slack\.com/[^\s\"'\\]+"), "[REDACTED_SLACK_WEBHOOK]"),
    (re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"(?i)(bearer\s+)(?!mock-token)[A-Za-z0-9._~+/=-]{12,}"), r"\1[REDACTED_TOKEN]"),
    (re.compile(r"(?i)(MARKET_API_TOKEN=)(?!mock-token|$)[^\s\"'\\]+"), r"\1[REDACTED_TOKEN]"),
]
DROP_TYPES = {"thinking", "redacted_thinking"}


def _is_reasoning(x) -> bool:
    return isinstance(x, dict) and isinstance(x.get("type"), str) and x["type"] in DROP_TYPES


def scrub(x):
    if isinstance(x, str):
        for pat, rep in PATTERNS:
            x = pat.sub(rep, x)
        return x
    if isinstance(x, list):
        return [scrub(i) for i in x if not _is_reasoning(i)]
    if isinstance(x, dict):
        return {k: scrub(v) for k, v in x.items() if k != "signature"}
    return x


def main(paths: list[str]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for p in paths:
        src = Path(p)
        dest = OUT / src.name
        n = 0
        with open(src, encoding="utf-8") as f, open(dest, "w", encoding="utf-8", newline="\n") as g:
            for line in f:
                if not line.strip():
                    continue
                g.write(json.dumps(scrub(json.loads(line)), ensure_ascii=False) + "\n")
                n += 1
        leaks = 0
        with open(dest, encoding="utf-8") as g:
            for line in g:
                o = json.loads(line)
                if _has_reasoning(o) or any(p.search(t) for t in _strings(o) for p, _ in PATTERNS[:4]):
                    leaks += 1
        assert leaks == 0, f"{dest.name}: {leaks} lines still contain reasoning blocks or secrets"
        print(f"{dest.name}: {n} lines, {dest.stat().st_size} bytes, verified clean")


def _strings(x):
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for v in x.values():
            yield from _strings(v)
    elif isinstance(x, list):
        for v in x:
            yield from _strings(v)


def _has_reasoning(x) -> bool:
    if isinstance(x, dict):
        return _is_reasoning(x) or any(_has_reasoning(v) for v in x.values())
    if isinstance(x, list):
        return any(_has_reasoning(i) for i in x)
    return False


if __name__ == "__main__":
    main(sys.argv[1:])
