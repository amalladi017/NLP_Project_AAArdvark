"""Create a fixed Codeforces test manifest and separate prompt/grading files."""

from __future__ import annotations

import argparse
import hashlib
import json
import urllib.parse
import urllib.request
from pathlib import Path


HERE = Path(__file__).resolve().parent
DATASET = "open-r1/codeforces"
CONFIG = "verifiable"
SPLIT = "test"
SOURCE_REVISION = "fbe3f6e903ee854eec2e69e9d96d0306cde59baf"
MAX_OFFICIAL_TESTS = 30
PUBLIC_FIELDS = (
    "id", "title", "description", "input_format", "output_format",
    "time_limit", "memory_limit", "examples",
)


def digest(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def get_json(url: str) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": "AAArdvark-eval/1"})
    with urllib.request.urlopen(request, timeout=90) as response:
        return json.load(response)


def source_revision() -> str:
    return str(get_json("https://huggingface.co/api/datasets/" + DATASET)["sha"])


def fetch_rows() -> list[dict]:
    rows: list[dict] = []
    total = None
    while total is None or len(rows) < total:
        query = urllib.parse.urlencode({"dataset": DATASET, "config": CONFIG,
                                        "split": SPLIT, "offset": len(rows),
                                        "length": 100})
        page = get_json("https://datasets-server.huggingface.co/rows?" + query)
        total = int(page["num_rows_total"])
        batch = [entry["row"] for entry in page["rows"]]
        if not batch:
            raise RuntimeError("dataset viewer returned no rows before the split ended")
        rows.extend(batch)
    return rows


def difficulty(rating: object) -> str | None:
    if not isinstance(rating, int) or isinstance(rating, bool):
        return None
    if rating <= 1200:
        return "easy"
    if 1300 <= rating <= 1900:
        return "medium"
    if rating >= 2000:
        return "hard"
    return None


def eligible(row: dict) -> bool:
    tests = row.get("official_tests")
    return bool(
        row.get("executable") is True
        and row.get("input_mode") == "stdio"
        and row.get("official_tests_complete") is True
        and not row.get("generated_checker")
        and isinstance(tests, list) and 0 < len(tests) <= MAX_OFFICIAL_TESTS
        and difficulty(row.get("rating"))
        and all(isinstance(row.get(key), str) and row[key].strip()
                for key in PUBLIC_FIELDS[:5])
        and all(isinstance(test, dict)
                and isinstance(test.get("input"), str)
                and isinstance(test.get("output"), str) for test in tests)
    )


def select(rows: list[dict], per_tier: int, seed: int) -> list[dict]:
    pools = {tier: [] for tier in ("easy", "medium", "hard")}
    for row in rows:
        if eligible(row):
            pools[difficulty(row["rating"])].append(row)
    chosen: list[dict] = []
    used_aliases: set[str] = set()
    for tier, pool in pools.items():
        pool.sort(key=lambda row: digest([seed, row["id"]]))
        picked = 0
        for row in pool:
            aliases = {str(row["id"]), *(str(alias) for alias in row.get("aliases") or [])}
            if aliases & used_aliases:
                continue
            chosen.append(row)
            used_aliases.update(aliases)
            picked += 1
            if picked == per_tier:
                break
        if picked != per_tier:
            raise ValueError(f"{tier}: need {per_tier} problems, found {picked} "
                             f"after filtering ({len(pool)} eligible)")
    return chosen


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--per-tier", type=int, default=2)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--manifest", type=Path, default=HERE / "manifest.json")
    parser.add_argument("--cache-dir", type=Path, default=HERE / "dataset-cache")
    args = parser.parse_args()
    if args.per_tier <= 0:
        parser.error("--per-tier must be positive")

    before = source_revision()
    if before != SOURCE_REVISION:
        raise RuntimeError(f"dataset revision changed: expected {SOURCE_REVISION}, got {before}")
    selected = select(fetch_rows(), args.per_tier, args.seed)
    if source_revision() != before:
        raise RuntimeError("dataset revision changed during download")

    cache = args.cache_dir.resolve()
    try:
        cache.relative_to(HERE)
    except ValueError:
        parser.error("--cache-dir must be inside LLM evaluation for portable manifest paths")
    entries = []
    for row in selected:
        name = row["id"].replace("/", "-")
        public = {key: row.get(key) for key in PUBLIC_FIELDS}
        tests = row["official_tests"]
        prompt_path = cache / "problems" / (name + ".json")
        tests_path = cache / "tests" / (name + ".json")
        write_json(prompt_path, public)
        write_json(tests_path, tests)
        entries.append({
            "id": row["id"], "title": row["title"],
            "rating": row["rating"], "difficulty": difficulty(row["rating"]),
            "problem_file": prompt_path.relative_to(HERE).as_posix(),
            "tests_file": tests_path.relative_to(HERE).as_posix(),
            "problem_sha256": digest(public), "tests_sha256": digest(tests),
            "test_count": len(tests),
        })
    manifest = {
        "schema_version": "aardvark-question-manifest-v1",
        "dataset": DATASET, "config": CONFIG, "split": SPLIT,
        "revision": SOURCE_REVISION, "seed": args.seed,
        "per_tier": args.per_tier,
        "filters": {"executable": True, "input_mode": "stdio",
                    "official_tests_complete": True, "checker": None,
                    "max_official_tests": MAX_OFFICIAL_TESTS},
        "problems": entries,
    }
    write_json(args.manifest, manifest)
    print(f"Selected {len(entries)} problems; manifest: {args.manifest}")
    for tier in ("easy", "medium", "hard"):
        print(tier + ": " + ", ".join(item["id"] for item in entries
                                       if item["difficulty"] == tier))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
