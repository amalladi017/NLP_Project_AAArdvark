"""Pure helpers for the qualitative columns: reasoning, failed tests, topics.

Kept free of file and Docker access so they can be unit-tested directly.
"""

from __future__ import annotations

import re
import traceback

MAX_FIELD_CHARS = 2000  # cap on each expected/actual value kept in details.jsonl

_THINK_BLOCK = re.compile(r"<(think|thinking)>(.*?)</\1>", re.S | re.I)
_THINK_OPEN = re.compile(r"<(?:think|thinking)>(.*)$", re.S | re.I)
_THINK_CLOSE = re.compile(r"</(?:think|thinking)>", re.I)


def split_reasoning(raw: str | None) -> tuple[str | None, str | None]:
    """Split a raw model response into (chain of thought, final answer).

    Reasoning models wrap their thinking in <think>...</think>. Three shapes
    occur: a complete block; an opening tag that never closes (the model ran
    out of tokens mid-thought); and a closing tag only (the chat template
    already inserted the opening tag into the prompt).
    """
    if not raw:
        return None, raw
    blocks = [m.group(2).strip() for m in _THINK_BLOCK.finditer(raw)]
    if blocks:
        return "\n\n".join(blocks), _THINK_BLOCK.sub("", raw).strip()
    opened = _THINK_OPEN.search(raw)
    if opened:
        return opened.group(1).strip(), raw[:opened.start()].strip()
    closed = _THINK_CLOSE.search(raw)
    if closed:
        return raw[:closed.start()].strip(), raw[closed.end():].strip()
    return None, raw.strip()


def clip(value: object, limit: int = MAX_FIELD_CHARS) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if len(text) <= limit else text[:limit] + f"... [{len(text) - limit} more chars]"


STDERR_MARKER = "\n\nstderr:\n"
SOLUTION_NAME = "solution.py"
_ERROR_LINE = re.compile(r"^([A-Za-z_][\w.]*)(?::|$)")  # `ValueError: msg` or bare `StopIteration`


def stderr_of(run_output: str | None) -> str | None:
    """The stderr section of a `run_code` result ("exit_code: ..\\n\\nstdout:..\\n\\nstderr:..")."""
    if run_output and STDERR_MARKER in run_output:
        return run_output.split(STDERR_MARKER, 1)[1].strip() or None
    return None


def error_type(stacktrace: str | None) -> str | None:
    """`ValueError` from the last line of a traceback (`ValueError: bad input`)."""
    for line in reversed((stacktrace or "").strip().splitlines()):
        if line.strip():  # only the last non-empty line names the exception
            found = _ERROR_LINE.match(line.strip())
            return found.group(1) if found else None
    return None


def syntax_error_trace(code: str | None) -> str | None:
    """The traceback Python prints for code that does not parse; None if it parses.

    Only compiles, never runs, the model's code.
    """
    if not code:
        return None
    try:
        compile(code, SOLUTION_NAME, "exec")
    except (SyntaxError, ValueError) as exc:  # ValueError: e.g. null bytes in source
        return "".join(traceback.format_exception_only(type(exc), exc)).strip()
    return None


def failed_tests(checks: list[dict] | None, run_outputs: list[str] | None = None) -> list[dict]:
    """The unit tests that did not pass, each with expected vs actual output.

    `error` is the Python stack trace the program printed to stderr, if any.
    Runs recorded before checks kept stderr fall back to `run_outputs`, the
    raw `run_code` results in test order (from the agent's trace).
    """
    rows = []
    for index, check in enumerate(checks or []):
        if check.get("passed") is True:
            continue
        stderr = check.get("stderr")
        if stderr is None and run_outputs and index < len(run_outputs):
            stderr = stderr_of(run_outputs[index])
        rows.append({"test": check.get("test"), "kind": check.get("kind"),
                     "input": clip(check.get("input")), "expected": clip(check.get("expected")),
                     "actual": clip(check.get("actual")),
                     "error": clip(stderr.strip()) if stderr and stderr.strip() else None,
                     "error_type": error_type(stderr)})
    return rows


# Problem statements carry no tags, so topics are guessed from keywords in the
# statement. A statement can match several topics; none matching gives "other".
TOPIC_RULES = {
    "graphs": r"\b(graph|vertex|vertices|edges?|trees?|nodes?|connected|adjacent|path)\b",
    "strings": r"\b(strings?|substrings?|palindrom\w*|characters?|letters?|lowercase|alphabet)\b",
    "number-theory": r"\b(prime|divisors?|divisible|gcd|lcm|modulo|remainder|coprime|factor\w*)\b|10\^9\s*\+\s*7|998\s*244\s*353",
    "geometry": r"\b(polygon|circle|rectangles?|triangles?|angles?|coordinates?|points?|segments?)\b",
    "games": r"\b(game|players?|optimally|wins?|turns?)\b",
    "grids": r"\b(grid|matrix|cells?|chessboard|rows? and columns?)\b",
    "bit-manipulation": r"\b(xor|bitwise|bits?|binary)\b",
    "arrays": r"\b(arrays?|permutation|sequence|subarray|subsequence)\b",
    "sorting-greedy": r"\b(sort\w*|minimi[sz]e|maximi[sz]e|minimum|maximum|lexicographically)\b",
}
_TOPICS = {name: re.compile(pattern, re.I) for name, pattern in TOPIC_RULES.items()}


def classify_topics(statement: str | None) -> list[str]:
    text = statement or ""
    topics = [name for name, pattern in _TOPICS.items() if pattern.search(text)]
    return topics or ["other"]
