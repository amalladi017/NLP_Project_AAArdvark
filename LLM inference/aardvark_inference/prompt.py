from __future__ import annotations

PROMPT_VERSION = "codeforces-python-v1"
SYSTEM_PROMPT = (
    "You are a competitive programming assistant. Solve the supplied problem "
    "using Python 3 and only the information in the problem statement. "
    "Return only complete, executable Python 3 source code. "
    "Do not include Markdown fences, explanations, or commentary. "
    "Use only the Python standard library. "
    "Read input from standard input and write output to standard output. "
    "Do not access the internet."
)


def build_user_prompt(problem: dict) -> str:
    required = ("id", "title", "description", "input_format", "output_format")
    for key in required:
        if not isinstance(problem.get(key), str) or not problem[key].strip():
            raise ValueError(f"Problem requires a nonempty string field: {key}")

    chunks = [
        f"Problem ID: {problem['id']}",
        f"Title: {problem['title']}",
        "Problem statement:\n" + problem["description"],
        "Input format:\n" + problem["input_format"],
        "Output format:\n" + problem["output_format"],
    ]
    if problem.get("time_limit") is not None:
        chunks.append(f"Time limit (seconds): {problem['time_limit']}")
    if problem.get("memory_limit") is not None:
        chunks.append(f"Memory limit (MB): {problem['memory_limit']}")
    examples = problem.get("examples") or []
    if not isinstance(examples, list):
        raise ValueError("Problem examples must be a list")
    for i, example in enumerate(examples, start=1):
        if not isinstance(example, dict) or not all(
            isinstance(example.get(k), str) for k in ("input", "output")
        ):
            raise ValueError(f"Malformed example {i}")
        chunks.append(
            f"Example {i} input:\n{example['input']}\n"
            f"Example {i} output:\n{example['output']}"
        )
    return "\n\n".join(chunks) + "\n\nCRITICAL: Output ONLY complete, executable Python 3 source code. Do NOT output any introductory text, conversational greetings, explanations, or markdown prose outside code blocks. Write the solution now."
