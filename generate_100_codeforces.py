import hashlib
import json
from pathlib import Path
import pyarrow.parquet as pq

HERE = Path(r"C:\Users\bektic\code\NLP_Project_AAArdvark\LLM evaluation")
CACHE_DIR = HERE / "dataset-cache"
RAW_DIR = CACHE_DIR / "raw_parquet"
MANIFEST_PATH = HERE / "manifest.json"

DATASET = "open-r1/codeforces"
CONFIG = "verifiable"
SPLIT = "train"
SOURCE_REVISION = "fbe3f6e903ee854eec2e69e9d96d0306cde59baf"
MAX_OFFICIAL_TESTS = 30
PUBLIC_FIELDS = (
    "id", "title", "description", "input_format", "output_format",
    "time_limit", "memory_limit", "examples",
)
SEED = 42

def digest(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()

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

def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8")

parquet_files = sorted(RAW_DIR.glob("train_*.parquet"))
print(f"Reading {len(parquet_files)} parquet files...")

pools = {"easy": [], "medium": [], "hard": []}
seen_ids = set()

for pf in parquet_files:
    table = pq.read_table(pf)
    for row in table.to_pylist():
        pid = row.get("id")
        if pid in seen_ids:
            continue
        if eligible(row):
            seen_ids.add(pid)
            diff = difficulty(row["rating"])
            pools[diff].append(row)

print("Eligible pools found:")
for t, pool in pools.items():
    print(f"  {t}: {len(pool)} eligible")

# Target: 34 easy, 33 medium, 33 hard = 100 problems total
targets = {"easy": 34, "medium": 33, "hard": 33}
chosen = []
used_aliases = set()

for tier, target in targets.items():
    pool = pools[tier]
    pool.sort(key=lambda row: digest([SEED, row["id"]]))
    picked = 0
    for row in pool:
        aliases = {str(row["id"]), *(str(alias) for alias in row.get("aliases") or [])}
        if aliases & used_aliases:
            continue
        chosen.append(row)
        used_aliases.update(aliases)
        picked += 1
        if picked == target:
            break
    if picked != target:
        raise ValueError(f"{tier}: requested {target}, only got {picked}")
    print(f"Selected {picked} problems for {tier}")

entries = []
for row in chosen:
    name = row["id"].replace("/", "-")
    public = {key: row.get(key) for key in PUBLIC_FIELDS}
    tests = row["official_tests"]
    prompt_path = CACHE_DIR / "problems" / (name + ".json")
    tests_path = CACHE_DIR / "tests" / (name + ".json")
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
    "revision": SOURCE_REVISION, "seed": SEED,
    "per_tier": 33,
    "filters": {"executable": True, "input_mode": "stdio",
                "official_tests_complete": True, "checker": None,
                "max_official_tests": MAX_OFFICIAL_TESTS},
    "problems": entries,
}

write_json(MANIFEST_PATH, manifest)
print(f"Successfully generated 100 Codeforces problems manifest at {MANIFEST_PATH}")
print(f"Total problems: {len(entries)}")
