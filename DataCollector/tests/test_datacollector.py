import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from datacollector.stats import Peaks, cpu_percent, cpu_seconds, memory_mb, parse_nvidia_smi
from datacollector.watcher import pair_from_output_mount

MB = 1024 * 1024


def query(path, sql):
    """Run a SELECT against the metrics database; rows come back as dicts."""
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(sql)]


def stats(total_ns, system, prev_total, prev_system, usage_mb, cache_mb=0):
    return {
        "cpu_stats": {"cpu_usage": {"total_usage": total_ns, "usage_in_usermode": total_ns * 3 // 4,
                                    "usage_in_kernelmode": total_ns // 4},
                      "system_cpu_usage": system, "online_cpus": 4},
        "precpu_stats": {"cpu_usage": {"total_usage": prev_total}, "system_cpu_usage": prev_system},
        "memory_stats": {"usage": usage_mb * MB, "stats": {"inactive_file": cache_mb * MB}},
    }


class StatsTests(unittest.TestCase):
    def test_cpu_seconds_is_cumulative_cpu_time(self):
        total, user, kernel = cpu_seconds(stats(2_000_000_000, 0, 0, 0, 1))
        self.assertEqual((total, user, kernel), (2.0, 1.5, 0.5))

    def test_cpu_percent_matches_docker_formula(self):
        # 1s of CPU over 2s of 4-core system time -> 0.5 cores -> 200%/4... docker: 1/8*4*100
        self.assertAlmostEqual(cpu_percent(stats(1_000_000_000, 8_000_000_000, 0, 0, 1)), 50.0)

    def test_first_sample_has_no_percent(self):
        self.assertIsNone(cpu_percent(stats(1, 5, 0, 5, 1)))

    def test_memory_excludes_reclaimable_cache(self):
        self.assertEqual(memory_mb(stats(0, 0, 0, 0, 100, cache_mb=30)), 70)

    def test_peaks_keep_maximum_and_last_cpu_total(self):
        peaks = Peaks()
        peaks.add(stats(1_000_000_000, 8_000_000_000, 0, 0, 50))
        peaks.add(stats(3_000_000_000, 12_000_000_000, 1_000_000_000, 8_000_000_000, 20))
        self.assertEqual(peaks.cpu_total, 3.0)
        self.assertEqual(peaks.peak_ram_mb, 50)
        self.assertAlmostEqual(peaks.peak_cpu_percent, 200.0)

    def test_nvidia_smi_parsing(self):
        self.assertEqual(parse_nvidia_smi("12, 3400\n7, 100\nbad line\n"), [(12.0, 3400.0), (7.0, 100.0)])


class PairTests(unittest.TestCase):
    def test_pair_from_mount(self):
        self.assertEqual(pair_from_output_mount("/run/desktop/mnt/host/d/x/runs/abc/problems/1A/qwen"),
                         ("1A", "qwen"))
        self.assertEqual(pair_from_output_mount("D:\\runs\\abc\\problems\\1A\\qwen"), ("1A", "qwen"))
        self.assertIsNone(pair_from_output_mount("/tmp/output"))


if __name__ == "__main__":
    unittest.main()
