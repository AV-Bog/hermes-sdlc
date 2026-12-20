"""Хеши стенда и переиспользование прогонов в серии.

Проверяем контракт, из-за которого пилоты до фиксации стенда нельзя было
переиспользовать: хеши детерминированы и чувствительны к правкам, расхождение
видно как дрейф, а `series.classify_run` не называет «готовым» прогон без
совпадающих хешей стенда.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
BENCH = ROOT / "bench"
if str(BENCH) not in sys.path:
    sys.path.insert(0, str(BENCH))

import bench_hash  # noqa: E402
import series  # noqa: E402


def sample_bench_hashes(**overrides: object) -> dict:
    base = {
        "schema": bench_hash.SCHEMA,
        "fixture_sha256": "a" * 64,
        "task_sha256": "b" * 64,
        "grader_sha256": "c" * 64,
        "plugin_sha256": "d" * 64,
        "harness_sha256": "e" * 64,
        "git_commit": "0" * 40,
        "git_dirty": False,
    }
    base.update(overrides)
    return base


class TreeHashTest(unittest.TestCase):
    def test_deterministic_and_sensitive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sub").mkdir()
            (root / "a.txt").write_text("one", encoding="utf-8")
            (root / "sub" / "b.txt").write_text("two", encoding="utf-8")
            (root / "__pycache__").mkdir()
            (root / "__pycache__" / "junk.pyc").write_bytes(b"junk")
            first = bench_hash._tree_sha256(root)
            self.assertEqual(first, bench_hash._tree_sha256(root))
            (root / "a.txt").write_text("changed", encoding="utf-8")
            self.assertNotEqual(first, bench_hash._tree_sha256(root))

    def test_missing_tree_is_none(self) -> None:
        self.assertIsNone(bench_hash._tree_sha256(Path("/nonexistent-bench-hash-tree")))


class ComputeBenchHashesTest(unittest.TestCase):
    def _graders_available(self) -> bool:
        return all((ROOT / "bench/tasks" / task / "grader.py").is_file() for task in bench_hash.TASKS)

    def test_real_tasks_have_all_hashes(self) -> None:
        for task in bench_hash.TASKS:
            prov = bench_hash.compute_bench_hashes(task, "deepseek")
            self.assertEqual(prov["schema"], bench_hash.SCHEMA)
            for field in bench_hash.HASH_FIELDS:
                value = prov[field]
                if field == "grader_sha256" and not (ROOT / "bench/tasks" / task / "grader.py").is_file():
                    self.assertIsNone(value, f"{task}.{field}")
                    continue
                self.assertIsInstance(value, str, f"{task}.{field}")
                self.assertEqual(len(value), 64, f"{task}.{field}")

    def test_fixture_hash_shared_between_tasks(self) -> None:
        if not self._graders_available():
            self.skipTest("graders are not published in this checkout")
        left = bench_hash.compute_bench_hashes("schedule-sync", "deepseek")
        right = bench_hash.compute_bench_hashes("spbu-timetable-bot", "deepseek")
        self.assertEqual(left["fixture_sha256"], right["fixture_sha256"])
        self.assertNotEqual(left["task_sha256"], right["task_sha256"])
        self.assertNotEqual(left["grader_sha256"], right["grader_sha256"])


class DriftTest(unittest.TestCase):
    def test_match_is_clean(self) -> None:
        prov = sample_bench_hashes()
        self.assertEqual(bench_hash.bench_hash_drift(prov, prov), [])
        self.assertEqual(bench_hash.bench_hash_problems(prov, prov), [])

    def test_git_fields_do_not_invalidate(self) -> None:
        prov = sample_bench_hashes()
        other = sample_bench_hashes(git_commit="f" * 40, git_dirty=True)
        self.assertTrue(bench_hash.hash_fields_equal(prov, other))
        self.assertEqual(bench_hash.bench_hash_drift(other, prov), [])

    def test_missing_and_schema(self) -> None:
        expected = sample_bench_hashes()
        self.assertEqual(bench_hash.bench_hash_drift(None, expected), ["missing"])
        self.assertIn("нет хешей стенда", bench_hash.bench_hash_problems(None, expected)[0])
        wrong_schema = sample_bench_hashes(schema=999)
        self.assertEqual(bench_hash.bench_hash_drift(wrong_schema, expected), ["schema"])

    def test_field_mismatch_named(self) -> None:
        expected = sample_bench_hashes()
        changed = sample_bench_hashes(fixture_sha256="f" * 64)
        self.assertEqual(bench_hash.bench_hash_drift(changed, expected), ["fixture_sha256"])
        problems = bench_hash.bench_hash_problems(changed, expected)
        self.assertEqual(len(problems), 1)
        self.assertIn("fixture_sha256", problems[0])


class ClassifyRunTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.runs = root / "runs"
        self.state = root / "state"
        self.expected = sample_bench_hashes()

    def classify(self, task: str, name: str) -> tuple[str, str]:
        with mock.patch.object(series, "RUNS", self.runs), \
                mock.patch.object(series, "STATE_ROOT", self.state):
            return series.classify_run(task, name, self.expected)

    def write_meta(self, task: str, name: str, meta: dict) -> None:
        path = self.state / task / name / "meta.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(meta), encoding="utf-8")

    def test_missing(self) -> None:
        status, _ = self.classify("schedule-sync", "deepseek-off-01")
        self.assertEqual(status, "missing")

    def test_reusable_only_when_valid_and_hashes_match(self) -> None:
        self.write_meta("schedule-sync", "deepseek-off-01",
                        {"valid": True, "bench_hashes": sample_bench_hashes()})
        status, _ = self.classify("schedule-sync", "deepseek-off-01")
        self.assertEqual(status, "reusable")

    def test_legacy_without_hashes_is_stale(self) -> None:
        self.write_meta("schedule-sync", "deepseek-off-01", {"valid": True})
        status, reason = self.classify("schedule-sync", "deepseek-off-01")
        self.assertEqual(status, "stale")
        self.assertIn("нет хешей стенда", reason)

    def test_invalid_and_no_meta(self) -> None:
        self.write_meta("schedule-sync", "deepseek-off-01",
                        {"valid": False, "invalid_reason": "agent_exit=2"})
        status, _ = self.classify("schedule-sync", "deepseek-off-01")
        self.assertEqual(status, "invalid")
        (self.state / "schedule-sync" / "deepseek-skill-01").mkdir(parents=True)
        status, _ = self.classify("schedule-sync", "deepseek-skill-01")
        self.assertEqual(status, "no-meta")


class EnvironmentMetaTest(unittest.TestCase):
    def test_environment_meta_reads_env(self) -> None:
        env = {
            "BENCH_ISOLATION": "container",
            "BENCH_IMAGE_DIGEST": "sha256:abc",
            "BENCH_HERMES_REF": "deadbeef",
        }
        with mock.patch.dict("os.environ", env, clear=False):
            meta = bench_hash.environment_meta()
        self.assertEqual(meta["isolation"], "container")
        self.assertEqual(meta["image_digest"], "sha256:abc")
        self.assertEqual(meta["hermes_ref"], "deadbeef")

    def test_isolation_override_wins(self) -> None:
        with mock.patch.dict("os.environ", {"BENCH_ISOLATION": "none"}, clear=False):
            meta = bench_hash.environment_meta(isolation="container")
        self.assertEqual(meta["isolation"], "container")

    def test_compute_bench_hashes_records_env(self) -> None:
        env = {
            "BENCH_ISOLATION": "container",
            "BENCH_IMAGE_DIGEST": "sha256:abc",
            "BENCH_HERMES_REF": "deadbeef",
        }
        with mock.patch.dict("os.environ", env, clear=False):
            prov = bench_hash.compute_bench_hashes("schedule-sync", "deepseek")
        self.assertEqual(prov["isolation"], "container")
        self.assertEqual(prov["image_digest"], "sha256:abc")
        self.assertEqual(prov["hermes_ref"], "deadbeef")

    def test_compute_bench_hashes_isolation_override(self) -> None:
        clean = {k: v for k, v in os.environ.items()
                 if k not in ("BENCH_ISOLATION", "BENCH_IMAGE_DIGEST", "BENCH_HERMES_REF", "HERMES_REF")}
        with mock.patch.dict("os.environ", clean, clear=True):
            prov = bench_hash.compute_bench_hashes("schedule-sync", "deepseek", isolation="sandbox-exec")
        self.assertEqual(prov["isolation"], "sandbox-exec")

    def test_drift_detects_env_mismatch_when_expected_has_it(self) -> None:
        expected = sample_bench_hashes(isolation="container", image_digest="sha256:abc",
                                       hermes_ref="deadbeef")
        same = sample_bench_hashes(isolation="container", image_digest="sha256:abc",
                                   hermes_ref="deadbeef")
        self.assertEqual(bench_hash.bench_hash_drift(same, expected), [])
        other = sample_bench_hashes(isolation="none", image_digest="sha256:abc",
                                    hermes_ref="deadbeef")
        self.assertEqual(bench_hash.bench_hash_drift(other, expected), ["isolation"])
        missing = sample_bench_hashes()
        self.assertEqual(bench_hash.bench_hash_drift(missing, expected),
                         ["isolation", "image_digest", "hermes_ref"])

    def test_drift_ignores_env_when_expected_has_no_env(self) -> None:
        # обратная совместимость: старый манифест без env-полей
        expected = sample_bench_hashes()
        got = sample_bench_hashes(isolation="container", image_digest="sha256:abc",
                                  hermes_ref="deadbeef")
        self.assertEqual(bench_hash.bench_hash_drift(got, expected), [])


class ManifestTest(unittest.TestCase):
    def test_roundtrip_and_drift_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runs = Path(tmp)
            with mock.patch.object(bench_hash, "RUNS", runs):
                path = bench_hash.write_manifest("deepseek")
                self.assertTrue(path.is_file())
                manifest, error = bench_hash.load_manifest("deepseek")
                self.assertIsNone(error)
                assert manifest is not None
                frozen = bench_hash.manifest_hashes(manifest)
                self.assertEqual(set(frozen), set(bench_hash.TASKS))

                resolved = bench_hash.resolve_expected("deepseek", list(bench_hash.TASKS))
                self.assertEqual(resolved["drift_tasks"], [])

                # Подмена хеша в манифесте: текущий стенд с ним уже разошёлся.
                tampered = dict(frozen["schedule-sync"])
                tampered["fixture_sha256"] = "f" * 64
                manifest["hashes_by_task"]["schedule-sync"] = tampered
                path.write_text(json.dumps(manifest), encoding="utf-8")
                resolved = bench_hash.resolve_expected("deepseek", ["schedule-sync"])
                self.assertEqual(resolved["drift_tasks"], ["schedule-sync"])
                self.assertEqual(resolved["expected"]["schedule-sync"]["fixture_sha256"], "f" * 64)

    def test_manifest_records_env_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runs = Path(tmp)
            env = {
                "BENCH_ISOLATION": "container",
                "BENCH_IMAGE_DIGEST": "sha256:img",
                "BENCH_HERMES_REF": "ref123",
            }
            with mock.patch.object(bench_hash, "RUNS", runs), \
                    mock.patch.dict("os.environ", env, clear=False):
                path = bench_hash.write_manifest("deepseek")
                manifest = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["isolation"], "container")
            self.assertEqual(manifest["image_digest"], "sha256:img")
            self.assertEqual(manifest["hermes_ref"], "ref123")
            for task_hashes in manifest["hashes_by_task"].values():
                self.assertEqual(task_hashes["isolation"], "container")
                self.assertEqual(task_hashes["image_digest"], "sha256:img")
                self.assertEqual(task_hashes["hermes_ref"], "ref123")

    def test_corrupt_manifest_is_error_not_silence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runs = Path(tmp)
            runs.mkdir(exist_ok=True)
            (runs / "series-manifest-deepseek.json").write_text("{broken", encoding="utf-8")
            with mock.patch.object(bench_hash, "RUNS", runs):
                manifest, error = bench_hash.load_manifest("deepseek")
            self.assertIsNone(manifest)
            self.assertIsNotNone(error)


if __name__ == "__main__":
    unittest.main()
