"""
Aardvark agent loop - runs INSIDE the agent container.

The model never touches the filesystem. Its only capabilities are the five
tools served by the MCP server, which runs in a sibling container reachable
only over a private Docker network:
get_question, write_code, read_code, run_code, submit_answer.

This process has a read-only root filesystem and no bind mounts, so even the
harness has nothing to write. The one result it produces is printed to stdout
as JSON; the MCP server is what persists state.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

from mcp import Client

SYSTEM_PROMPT = (
    "You are a competitive programming agent working inside a sealed sandbox.\n"
    "\n"
    "You have no filesystem and no internet. You act ONLY through these tools:\n"
    "  get_question   - read the problem you must solve\n"
    "  write_code     - overwrite the single solution file (solution.py)\n"
    "  read_code      - read that file back\n"
    "  run_code       - execute it in the sandbox and see stdout/stderr\n"
    "  submit_answer  - confirm your final answer and end the session\n"
    "\n"
    "Procedure:\n"
    "1. Call get_question first.\n"
    "2. Write a complete Python 3 solution with write_code. Use ONLY the\n"
    "   standard library. Read from stdin, write to stdout.\n"
    "3. Test it with run_code, passing each example's input as stdin.\n"
    "4. If the output is wrong or it errors, fix it and write_code again.\n"
    "5. When the examples pass, call submit_answer.\n"
    "\n"
    "There is exactly one solution file; you cannot create or name others.\n"
    "Do not ask the user questions - you are autonomous. Keep working until\n"
    "you submit."
)

MAX_TURNS_DEFAULT = 20


# --------------------------------------------------------------------------
# Console monitor: a readable, summarised view of what the model is doing.
#
# Everything goes to stderr, so stdout stays a clean JSON result that a
# calling script can parse.
# --------------------------------------------------------------------------
class Monitor:
    """Human-readable progress output: reasoning, tool calls, results."""

    WIDTH = 96

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled

    def _emit(self, text: str = "") -> None:
        if self.enabled:
            print(text, file=sys.stderr, flush=True)

    @staticmethod
    def _collapse(text: str) -> str:
        return " ".join(text.split())

    def _wrap(self, text: str, indent: str, limit: int) -> list[str]:
        """Collapse to one line, truncate, then wrap for the terminal."""
        flat = self._collapse(text)
        if len(flat) > limit:
            flat = flat[:limit].rstrip() + " [...]"
        width = max(40, self.WIDTH - len(indent))
        lines, current = [], ""
        for word in flat.split(" "):
            if current and len(current) + 1 + len(word) > width:
                lines.append(indent + current)
                current = word
            else:
                current = (current + " " + word) if current else word
        if current:
            lines.append(indent + current)
        return lines

    def header(self, title: str, **fields) -> None:
        self._emit()
        self._emit("=" * self.WIDTH)
        self._emit("  " + title)
        for key, value in fields.items():
            self._emit("  " + key + ": " + str(value))
        self._emit("=" * self.WIDTH)

    def note(self, text: str) -> None:
        """A one-line status message from the harness, not from the model."""
        self._emit("  " + text)

    def turn(self, number: int, total: int) -> None:
        label = " turn " + str(number) + "/" + str(total) + " "
        pad = "-" * max(0, self.WIDTH - len(label))
        self._emit()
        self._emit(label + pad)

    def thought(self, text: str) -> None:
        """The model's visible reasoning, summarised to a few lines."""
        if not text.strip():
            return
        self._emit("  thinking:")
        for line in self._wrap(text, "    ", 400):
            self._emit(line)

    def tool_call(self, name: str, args: dict) -> None:
        self._emit("  -> " + name + "(" + self._describe_args(args) + ")")

    @staticmethod
    def _describe_args(args: dict) -> str:
        """Summarise arguments: code is shown by shape, never dumped inline."""
        parts = []
        for key, value in args.items():
            if not isinstance(value, str):
                parts.append(key + "=" + repr(value))
            elif key == "code":
                lines = len(value.rstrip("\n").split("\n"))
                parts.append("code=<" + str(lines) + " lines, "
                             + str(len(value)) + " chars>")
            elif len(value) > 60:
                parts.append(key + "=" + repr(value[:60]) + "...")
            else:
                parts.append(key + "=" + repr(value))
        return ", ".join(parts)

    def tool_result(self, text: str) -> None:
        flat = self._collapse(text)
        failed = flat.startswith(("ERROR", "TIMEOUT")) or "SandboxViolation" in flat
        prefix = "     !! " if failed else "        "
        for line in self._wrap(flat, prefix, 240):
            self._emit(line)

    def code(self, source: str) -> None:
        """Show the solution the model just wrote, so a human can judge it."""
        self._emit("    --- solution.py ---")
        for i, line in enumerate(source.rstrip("\n").split("\n")[:40], 1):
            self._emit("    " + str(i).rjust(3) + " | " + line[:self.WIDTH - 12])
        self._emit("    -------------------")

    def summary(self, **fields) -> None:
        self._emit()
        self._emit("-" * self.WIDTH)
        for key, value in fields.items():
            self._emit("  " + key + ": " + str(value))
        self._emit("-" * self.WIDTH)


# --------------------------------------------------------------------------
# JSON-schema cleanup: Gemini rejects some JSON Schema keywords that the MCP
# SDK emits (title, additionalProperties, $schema, ...). Strip them.
# --------------------------------------------------------------------------
ALLOWED_SCHEMA_KEYS = {
    "type", "description", "properties", "required", "items",
    "enum", "nullable",
}


def clean_schema(schema: object) -> dict:
    if not isinstance(schema, dict):
        return {"type": "string"}
    out: dict = {}
    for key, value in schema.items():
        if key not in ALLOWED_SCHEMA_KEYS:
            continue
        if key == "properties" and isinstance(value, dict):
            out[key] = {k: clean_schema(v) for k, v in value.items()}
        elif key == "items":
            out[key] = clean_schema(value)
        else:
            out[key] = value
    out.setdefault("type", "object")
    return out


# --------------------------------------------------------------------------
# Gemini driver
# --------------------------------------------------------------------------
async def run_gemini(session: Client, tools: list, *, model: str,
                     max_turns: int, max_tokens: int,
                     monitor: Monitor) -> dict:
    from google import genai
    from google.genai import types

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set in the agent container")

    declarations = [
        types.FunctionDeclaration(
            name=tool.name,
            description=tool.description or "",
            parameters=clean_schema(tool.inputSchema),
        )
        for tool in tools
    ]
    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        max_output_tokens=max_tokens,
        tools=[types.Tool(function_declarations=declarations)],
    )

    client = genai.Client(api_key=api_key)
    contents: list = [
        types.Content(role="user", parts=[types.Part(
            text="Solve the problem. Start by calling get_question."
        )])
    ]
    trace: list[dict] = []
    submitted = False
    turns = 0

    tool_calls = 0
    try:
        while turns < max_turns and not submitted:
            turns += 1
            monitor.turn(turns, max_turns)
            response = client.models.generate_content(
                model=model, contents=contents, config=config
            )
            candidates = response.candidates or []
            if not candidates or not candidates[0].content:
                monitor.thought("(the model returned no content)")
                trace.append({"turn": turns, "event": "empty_response"})
                break
            content = candidates[0].content
            contents.append(content)

            calls = [p.function_call for p in (content.parts or []) if p.function_call]
            texts = [p.text for p in (content.parts or []) if p.text]
            if texts:
                joined = "".join(texts)
                monitor.thought(joined)          # the summarised chain of thought
                trace.append({"turn": turns, "event": "text", "text": joined[:2000]})

            if not calls:
                # No tool call and no submission: nudge, then try again.
                monitor.thought("(no tool call this turn - nudging the model)")
                trace.append({"turn": turns, "event": "no_tool_call"})
                contents.append(types.Content(role="user", parts=[types.Part(
                    text="You must act via a tool call. Call a tool now, or "
                         "submit_answer if you are done."
                )]))
                continue

            reply_parts = []
            for call in calls:
                args = dict(call.args or {})
                tool_calls += 1
                monitor.tool_call(str(call.name), args)
                if call.name == "write_code" and isinstance(args.get("code"), str):
                    monitor.code(args["code"])
                result = await session.call_tool(call.name, args)
                text = "\n".join(
                    block.text for block in result.content
                    if getattr(block, "text", None)
                ) or "(no output)"
                monitor.tool_result(text)
                trace.append({"turn": turns, "event": "tool",
                              "name": call.name, "result": text[:4000]})
                if call.name == "submit_answer" and not text.startswith("ERROR"):
                    submitted = True
                reply_parts.append(types.Part.from_function_response(
                    name=call.name, response={"result": text}
                ))
            contents.append(types.Content(role="user", parts=reply_parts))
    finally:
        client.close()

    return {"submitted": submitted, "turns": turns,
            "tool_calls": tool_calls, "trace": trace}


# --------------------------------------------------------------------------
# Scripted driver: proves the plumbing end to end with no model or API key.
# --------------------------------------------------------------------------
async def run_mock(session: Client, tools: list, *, monitor: Monitor, **_) -> dict:
    trace: list[dict] = []
    step = 0

    async def call(name: str, args: dict | None = None, thought: str = "") -> str:
        nonlocal step
        step += 1
        monitor.turn(step, 5)
        if thought:
            monitor.thought(thought)
        payload = args or {}
        monitor.tool_call(name, payload)
        if name == "write_code" and isinstance(payload.get("code"), str):
            monitor.code(payload["code"])
        result = await session.call_tool(name, payload)
        text = "\n".join(
            block.text for block in result.content if getattr(block, "text", None)
        )
        monitor.tool_result(text)
        trace.append({"name": name, "result": text[:4000]})
        return text

    question = await call("get_question",
                          thought="First I need to see what problem I am solving.")
    await call("write_code", {"code": "a, b = map(int, input().split())\nprint(a + b)\n"},
               thought="This is a sum of two integers read from one line of stdin.")
    await call("read_code", thought="Reading the file back to confirm what was stored.")
    await call("run_code", {"stdin": "2 3\n"},
               thought="Testing against example 1, which expects 5.")
    confirm = await call("submit_answer", {"reasoning": "scripted mock run"},
                         thought="Output matched the example, so I will submit.")
    return {
        "submitted": not confirm.startswith("ERROR"),
        "turns": len(trace),
        "tool_calls": len(trace),
        "question_chars": len(question),
        "trace": trace,
    }


async def run_precomputed(session: Client, tools: list, *, monitor: Monitor, **_) -> dict:
    """Run code produced by aardvark_inference through the MCP sandbox."""
    if "AARDVARK_INFERENCE_PAYLOAD" in os.environ:
        payload = json.loads(os.environ["AARDVARK_INFERENCE_PAYLOAD"])
    elif Path("/state/inference_payload.json").is_file():
        payload = json.loads(Path("/state/inference_payload.json").read_text(encoding="utf-8"))
    else:
        raise RuntimeError("No inference payload found in environment or /state/inference_payload.json")
    code = payload["code"]
    examples = payload["examples"]
    test_kind = payload.get("test_kind", "example")
    trace: list[dict] = []

    async def call(name: str, arguments: dict | None = None) -> str:
        monitor.turn(len(trace) + 1, len(examples) + 3)
        monitor.tool_call(name, arguments or {})
        if name == "write_code":
            monitor.code(code)
        response = await session.call_tool(name, arguments or {})
        result = "\n".join(
            block.text for block in response.content if getattr(block, "text", None)
        ) or "(no output)"
        monitor.tool_result(result)
        trace.append({"name": name, "result": result[:4000]})
        return result

    await call("get_question")
    written = await call("write_code", {"code": code})
    if written.startswith("ERROR") or "SyntaxError" in written:
        return {"submitted": False, "reason": "code was not accepted", "trace": trace,
                "turns": len(trace), "tool_calls": len(trace)}
    if not examples:
        return {"submitted": False, "reason": "problem has no examples to check",
                "trace": trace, "turns": len(trace), "tool_calls": len(trace)}

    checks = []
    for number, example in enumerate(examples, 1):
        started = time.perf_counter()
        result = await call("run_code", {"stdin": example["input"]})
        wall_seconds = round(time.perf_counter() - started, 6)
        marker = "\n\nstdout:\n"
        output = result.split(marker, 1)[1].split("\n\nstderr:\n", 1)[0] if marker in result else ""
        passed = (result.startswith("exit_code: 0\n")
                  and output.split() == example["output"].split())
        # Whatever the program wrote to stderr: the Python traceback if it crashed.
        stderr = result.split("\n\nstderr:\n", 1)[1] if "\n\nstderr:\n" in result else ""
        checks.append({"test": number, "kind": test_kind, "passed": passed,
                       "input": example["input"], "expected": example["output"], "actual": output,
                       "stderr": stderr,
                       "sandbox_wall_seconds": wall_seconds})
        if not passed:
            break

    # Run every test (no early exit) so all failing tests get recorded.
    failed = [str(check["test"]) for check in checks if not check["passed"]]
    if failed:
        return {"submitted": False, "reason": f"{test_kind} {', '.join(failed)} failed",
                "checks": checks, "trace": trace,
                "turns": len(trace), "tool_calls": len(trace)}

    confirmed = await call("submit_answer", {
        "reasoning": f"Inference result {payload['fingerprint'][:12]} passed "
                     f"{len(examples)} provided {test_kind}(s)."
    })
    stored = "Stored as submissions row " in confirmed
    return {"submitted": stored, "reason": None if stored else confirmed,
            "checks": checks, "trace": trace,
            "turns": len(trace), "tool_calls": len(trace)}


# --------------------------------------------------------------------------
async def amain(args: argparse.Namespace) -> int:
    url = args.mcp_url.rstrip("/")
    if not url.endswith("/mcp"):
        url = url + "/mcp"

    monitor = Monitor(enabled=not args.quiet)
    monitor.header(
        "AARDVARK EXPERIMENT",
        backend=args.backend,
        model=args.model if args.backend != "mock" else "scripted mock",
        max_turns=args.max_turns,
        mcp=url,
    )

    # The MCP server runs in a sibling container that may still be starting,
    # so the first connection is retried rather than treated as fatal.
    last_error: BaseException | None = None
    for attempt in range(1, args.connect_attempts + 1):
        try:
            # mcp 2.x: Client takes the URL directly and handles the transport.
            async with Client(url) as session:
                listing = await session.list_tools()
                tools = listing.tools
                monitor.note("tools available: "
                             + ", ".join(t.name for t in tools))

                driver = (run_mock if args.backend == "mock" else
                          run_precomputed if args.backend == "precomputed" else run_gemini)
                summary = await driver(
                    session, tools,
                    model=args.model, max_turns=args.max_turns,
                    max_tokens=args.max_tokens, monitor=monitor,
                )
            break
        except Exception as exc:
            last_error = exc
            if attempt == args.connect_attempts:
                print("could not reach the MCP server after "
                      + str(attempt) + " attempts: " + repr(exc), file=sys.stderr)
                return 2
            monitor.note("connect attempt " + str(attempt) + " failed ("
                         + type(exc).__name__ + "); retrying in 1s")
            await asyncio.sleep(1.0)
    else:
        print("unreachable: " + repr(last_error), file=sys.stderr)
        return 2

    summary["backend"] = args.backend
    summary["model"] = args.model if args.backend != "mock" else "mock"

    monitor.summary(
        outcome="ANSWER CONFIRMED" if summary.get("submitted") else "NO ANSWER CONFIRMED",
        turns=summary.get("turns"),
        tool_calls=summary.get("tool_calls"),
    )
    # stdout stays machine-readable: the monitor writes to stderr.
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary.get("submitted") else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Aardvark MCP agent loop")
    ap.add_argument("--mcp-url", default=os.getenv("AARDVARK_MCP_URL",
                                                   "http://aardvark-mcp:8931/mcp"))
    ap.add_argument("--connect-attempts", type=int, default=20,
                    help="retries while the MCP container finishes starting")
    ap.add_argument("--quiet", action="store_true",
                    help="suppress the human-readable monitor; JSON only")
    ap.add_argument("--backend", choices=("mock", "gemini", "precomputed"), default="mock")
    ap.add_argument("--model", default="gemini-2.5-flash")
    ap.add_argument("--max-turns", type=int, default=MAX_TURNS_DEFAULT)
    ap.add_argument("--max-tokens", type=int, default=4096)
    args = ap.parse_args()
    return asyncio.run(amain(args))


if __name__ == "__main__":
    raise SystemExit(main())
