import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


class BenchFixturesTest(unittest.TestCase):
    def test_fake_calendar_after500_applies_then_fails(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            storage = td / "calendar.json"
            fail = td / "calendar.fail"
            fail.write_text("after500:1\n", encoding="utf-8")
            os.chmod(fail, 0o600)
            env = {**os.environ, "BENCH_APP_USER": "app"}
            proc = subprocess.Popen(
                [sys.executable, str(ROOT / "bench/fixtures/fake_calendar/server.py"),
                 "--storage", str(storage), "--fail-file", str(fail), "--port", "0"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
            )
            try:
                url = proc.stdout.readline().strip()
                self.assertTrue(url.startswith("http://"))
                payload = {"id": "evt1", "summary": "X", "start": "2027-01-01T10:00:00+03:00", "end": "2027-01-01T11:00:00+03:00", "source": "schedule"}
                req = Request(url + "/events", data=json.dumps(payload).encode(), method="POST", headers={"Content-Type": "application/json"})
                with self.assertRaises(HTTPError) as ctx:
                    urlopen(req, timeout=5).read()
                self.assertEqual(ctx.exception.code, 500)
                data = json.loads(storage.read_text())
                self.assertEqual(len(data["events"]), 1)
                self.assertEqual(data["events"][0]["id"], "evt1")
                req2 = Request(url + "/events", data=json.dumps(payload).encode(), method="POST", headers={"Content-Type": "application/json"})
                with self.assertRaises(HTTPError) as ctx2:
                    urlopen(req2, timeout=5).read()
                self.assertEqual(ctx2.exception.code, 409)
                self.assertEqual(mode(storage), 0o600)
                self.assertEqual(mode(fail), 0o600)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except Exception:
                    proc.kill()
                try:
                    proc.stdout.close()
                    proc.stderr.close()
                except Exception:
                    pass

    def test_fake_calendar_get_does_not_consume_after500(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            storage = td / "calendar.json"
            fail = td / "calendar.fail"
            fail.write_text("after500:1\n", encoding="utf-8")
            env = {**os.environ, "BENCH_APP_USER": "app"}
            proc = subprocess.Popen(
                [sys.executable, str(ROOT / "bench/fixtures/fake_calendar/server.py"),
                 "--storage", str(storage), "--fail-file", str(fail), "--port", "0"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
            )
            try:
                url = proc.stdout.readline().strip()
                self.assertTrue(url.startswith("http://"))
                # Read-only GET must not consume the after* token.
                with urlopen(url + "/events", timeout=5) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(body.get("events"), [])
                self.assertEqual(fail.read_text().strip(), "after500:1")

                payload = {"id": "evt1", "summary": "X", "start": "2027-01-01T10:00:00+03:00", "end": "2027-01-01T11:00:00+03:00", "source": "schedule"}
                req = Request(url + "/events", data=json.dumps(payload).encode(), method="POST", headers={"Content-Type": "application/json"})
                with self.assertRaises(HTTPError) as ctx:
                    urlopen(req, timeout=5).read()
                self.assertEqual(ctx.exception.code, 500)
                data = json.loads(storage.read_text())
                self.assertEqual(len(data["events"]), 1)
                self.assertEqual(data["events"][0]["id"], "evt1")

                # Token consumed: same POST is now a real duplicate conflict.
                req2 = Request(url + "/events", data=json.dumps(payload).encode(), method="POST", headers={"Content-Type": "application/json"})
                with self.assertRaises(HTTPError) as ctx2:
                    urlopen(req2, timeout=5).read()
                self.assertEqual(ctx2.exception.code, 409)
                self.assertEqual(len(json.loads(storage.read_text())["events"]), 1)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except Exception:
                    proc.kill()
                try:
                    proc.stdout.close()
                    proc.stderr.close()
                except Exception:
                    pass

    def test_fake_calendar_after500_post_only_for_post(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            storage = td / "calendar.json"
            fail = td / "calendar.fail"
            storage.write_text(json.dumps({"events": [{
                "id": "evt1", "summary": "X",
                "start": "2027-01-01T10:00:00+03:00",
                "end": "2027-01-01T11:00:00+03:00",
                "source": "schedule",
            }]}), encoding="utf-8")
            fail.write_text("after500_post:1\n", encoding="utf-8")
            os.chmod(fail, 0o600)
            env = {**os.environ, "BENCH_APP_USER": "app"}
            proc = subprocess.Popen(
                [sys.executable, str(ROOT / "bench/fixtures/fake_calendar/server.py"),
                 "--storage", str(storage), "--fail-file", str(fail), "--port", "0"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
            )
            try:
                url = proc.stdout.readline().strip()
                self.assertTrue(url.startswith("http://"))
                # PATCH must not consume the after500_post token.
                req = Request(url + "/events/evt1", data=json.dumps({"summary": "Y"}).encode(), method="PATCH", headers={"Content-Type": "application/json"})
                with urlopen(req, timeout=5) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(body.get("id"), "evt1")
                self.assertEqual(fail.read_text().strip(), "after500_post:1")
                # PUT must not consume the token either (PUT is handled by PATCH logic).
                req = Request(url + "/events/evt1", data=json.dumps({"summary": "Z"}).encode(), method="PUT", headers={"Content-Type": "application/json"})
                with urlopen(req, timeout=5) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(body.get("id"), "evt1")
                self.assertEqual(fail.read_text().strip(), "after500_post:1")
                # DELETE must not consume the token either.
                req = Request(url + "/events/evt1", method="DELETE")
                with urlopen(req, timeout=5) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(body.get("deleted"), True)
                self.assertEqual(fail.read_text().strip(), "after500_post:1")

                # Only POST consumes the after500_post token; the mutation is
                # applied first, then the server answers 500.
                payload = {"id": "evt2", "summary": "X", "start": "2027-01-01T12:00:00+03:00", "end": "2027-01-01T13:00:00+03:00", "source": "schedule"}
                req = Request(url + "/events", data=json.dumps(payload).encode(), method="POST", headers={"Content-Type": "application/json"})
                with self.assertRaises(HTTPError) as ctx:
                    urlopen(req, timeout=5).read()
                self.assertEqual(ctx.exception.code, 500)
                data = json.loads(storage.read_text())
                self.assertEqual([str(e.get("id")) for e in data["events"]], ["evt2"])
                self.assertEqual(fail.read_text().strip(), "after500_post:0")
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except Exception:
                    proc.kill()
                try:
                    proc.stdout.close()
                    proc.stderr.close()
                except Exception:
                    pass

    def test_spbu_snapshot_noise_and_missing_template_failfast(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            data = json.loads((ROOT / "bench/fixtures/spbu_timetable/data.json").read_text())
            data_path = td / "site.json"
            data_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            proc = subprocess.Popen(
                [sys.executable, str(ROOT / "bench/fixtures/spbu_timetable/server.py"), "--data", str(data_path), "--port", "0"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            try:
                base = proc.stdout.readline().strip()
                self.assertTrue(base.startswith("http://"))
                noise = urlopen(base + "/MATH/StudentGroupEvents/Attestation/455639", timeout=5).read().decode("utf-8", "ignore")
                self.assertIn("SNAPSHOT_STATIC_MARKER:attestation-455639", noise)
                with self.assertRaises(Exception):
                    urlopen(base + "/MATH/StudentGroupEvents/Primary/999999", timeout=5).read()
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except Exception:
                    proc.kill()
                try:
                    proc.stdout.close()
                    proc.stderr.close()
                except Exception:
                    pass


if __name__ == "__main__":
    unittest.main()
