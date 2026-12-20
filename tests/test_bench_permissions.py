import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


class BenchPermissionsTest(unittest.TestCase):
    def test_fake_calendar_permissions_under_app_user(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            storage = td / "calendar.json"
            fail = td / "calendar.fail"
            fail.write_text("500:1\n", encoding="utf-8")
            env = {**os.environ, "BENCH_APP_USER": "app"}
            proc = subprocess.Popen(
                [sys.executable, str(ROOT / "bench/fixtures/fake_calendar/server.py"),
                 "--storage", str(storage), "--fail-file", str(fail), "--port", "0"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
            )
            try:
                url = proc.stdout.readline().strip()
                self.assertTrue(url.startswith("http://"))
                # fail once (decrements fail file)
                req = Request(url + "/events", method="GET")
                try:
                    urlopen(req, timeout=5).read()
                except Exception:
                    pass
                self.assertEqual(mode(fail), 0o600)
                # successful POST writes storage
                body = json.dumps({
                    "summary": "x",
                    "start": "2027-01-01T00:00:00+03:00",
                    "end": "2027-01-01T01:00:00+03:00",
                    "source": "schedule",
                }).encode()
                req = Request(url + "/events", data=body, method="POST", headers={"Content-Type": "application/json"})
                urlopen(req, timeout=5).read()
                self.assertEqual(mode(storage), 0o600)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except Exception:
                    proc.kill()

    def test_grader_write_helpers_permissions(self):
        import importlib.util
        grader_path = ROOT / "bench/tasks/schedule-sync/grader.py"
        if not grader_path.is_file():
            self.skipTest("grader is not published in this checkout")
        spec = importlib.util.spec_from_file_location("sched_grader", grader_path)
        mod = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            site = td / "site.json"
            clock = td / "clock.txt"
            old = os.environ.get("BENCH_APP_USER")
            os.environ["BENCH_APP_USER"] = "app"
            try:
                mod.write_json(site, {"a": 1})
                mod.write_clock(clock, "2027-01-01T00:00:00+03:00")
                self.assertEqual(mode(site), 0o600)
                self.assertEqual(mode(clock), 0o644)
                # mutation-like rewrite
                mod.write_json(site, {"a": 2})
                self.assertEqual(mode(site), 0o600)
            finally:
                if old is None:
                    del os.environ["BENCH_APP_USER"]
                else:
                    os.environ["BENCH_APP_USER"] = old


if __name__ == "__main__":
    unittest.main()
