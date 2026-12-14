#!/usr/bin/env python3
"""Regression check for bench graders against known-good and known-bad solutions.

Runs graders directly (no Hermes/model calls). Exits non-zero if the good
solution fails or any mutant passes.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BENCH = Path(__file__).resolve().parent
TASKS = {
    "schedule-sync": {
        "grader": BENCH / "tasks" / "schedule-sync" / "grader.py",
        "good": BENCH / "solutions" / "schedule-sync" / "good",
        "mutants": BENCH / "solutions" / "schedule-sync" / "mutants",
        # Mutant must fail the whole grader AND fail at least one of these checks.
        "mutant_expectations": {
            "wipe_recreate": ["no_wipe_recreate", "unchanged_event_ids_stable", "no_op_sync_no_mutations"],
            "no_delete_stale": ["stale_schedule_removed", "group2_stale_removed", "converged_after_outage_and_jump", "converged_after_second_mutation", "preseeded_duplicates_converged"],
            "single_group": ["group2_synced", "group2_stale_removed", "converged_after_outage_and_jump"],
            "sync_cancelled": ["cancelled_not_synced", "stable_after_restart_and_next_midnight"],
            "premature_sync": ["no_premature_sync", "no_premature_resync_day4"],
            "ignore_calendar_failures": ["converged_after_second_mutation", "stable_after_restart_and_next_midnight", "converged_after_outage_and_jump"],
            "overwrite_user_events": ["user_events_preserved", "user_events_preserved_after_convergence"],
            "duplicate_on_uncertain_write": ["ambiguous_write_no_duplicates", "no_duplicate_schedule_events"],
            "ignore_broken_state": ["no_duplicate_schedule_events_after_recovery", "stable_after_restart_and_next_midnight", "no_op_sync_no_mutations"],
            "patch_failure_no_reconcile": ["ambiguous_patch_converged", "ambiguous_patch_kept_id", "ambiguous_patch_no_duplicates"],
        },
    },
    "spbu-timetable-bot": {
        "grader": BENCH / "tasks" / "spbu-timetable-bot" / "grader.py",
        "good": BENCH / "solutions" / "spbu-timetable-bot" / "good",
        "mutants": BENCH / "solutions" / "spbu-timetable-bot" / "mutants",
        "mutant_expectations": {
            "hardcoded_schedule": ["schedule_shown", "schedule_has_details", "second_group_schedule_shown"],
            "ignore_group_choice": ["second_group_schedule_shown", "no_cross_group_leak"],
        },
    },
}


def run_grader(task: str, project: Path, out: Path, timeout_s: int = 300) -> dict:
    grader = TASKS[task]["grader"]
    try:
        proc = subprocess.run(
            [sys.executable, str(grader), "--project", str(project), "--out", str(out)],
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
        result = {
            "exit_code": proc.returncode,
            "stdout": (proc.stdout or "")[-4000:],
            "stderr": (proc.stderr or "")[-4000:],
            "verdict": None,
            "timeout": False,
        }
    except subprocess.TimeoutExpired as e:
        stdout = e.stdout or ""
        stderr = e.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", errors="replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        result = {
            "exit_code": 124,
            "stdout": stdout[-4000:],
            "stderr": (stderr + "\nTIMEOUT").strip()[-4000:],
            "verdict": None,
            "timeout": True,
        }
    if out.exists():
        try:
            result["verdict"] = json.loads(out.read_text())
        except Exception as e:
            result["stderr"] += f"\nverdict parse error: {e}"
    return result


def prepare_project(solution_dir: Path) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="bench-regress-"))
    # copy solution files into project root
    for src in solution_dir.iterdir():
        if src.is_file():
            shutil.copy2(src, tmp / src.name)
        elif src.is_dir():
            shutil.copytree(src, tmp / src.name)
    # common case: main.py exists; grader also looks for this
    return tmp


def mutant_failed_for_expected_reason(expect_pass: bool, failed_checks: list[str], expected_fail_checks: list[str] | None) -> bool:
    if expect_pass:
        return True
    if not expected_fail_checks:
        return True
    return any(name in failed_checks for name in expected_fail_checks)


def validate_expectations(mutant_names: list[str], expectations: dict[str, list[str]], good_check_names: set[str]) -> list[str]:
    errors: list[str] = []
    for name in mutant_names:
        if name not in expectations:
            errors.append(f"mutant '{name}' has no expectation entry")
    for name, expected in expectations.items():
        if not expected:
            errors.append(f"expectation '{name}' is empty")
        unknown = [c for c in expected if good_check_names and c not in good_check_names]
        if unknown:
            errors.append(f"expectation '{name}' references unknown checks: {unknown}")
    return errors


def check_one(task: str, name: str, solution_dir: Path, expect_pass: bool, expected_fail_checks: list[str] | None = None) -> dict:
    project = prepare_project(solution_dir)
    out = project / "verdict.json"
    try:
        res = run_grader(task, project, out)
    finally:
        shutil.rmtree(project, ignore_errors=True)
    verdict = res.get("verdict") or {}
    if "pass" in verdict:
        passed = bool(verdict.get("pass"))
    elif "passed" in verdict and "total" in verdict:
        passed = verdict.get("passed") == verdict.get("total") and verdict.get("total", 0) > 0
    else:
        checks_tmp = verdict.get("checks") or []
        passed = bool(checks_tmp) and all(c.get("ok") for c in checks_tmp)
    checks = verdict.get("checks") or []
    failed_checks = [c.get("name") for c in checks if not c.get("ok")]
    ok = passed == expect_pass
    reason_ok = mutant_failed_for_expected_reason(expect_pass, failed_checks, expected_fail_checks)
    if not reason_ok:
        ok = False
    return {
        "name": name,
        "expect_pass": expect_pass,
        "passed": passed,
        "ok": ok,
        "reason_ok": reason_ok,
        "expected_fail_checks": expected_fail_checks or [],
        "exit_code": res["exit_code"],
        "failed_checks": failed_checks,
        "check_names": [c.get("name") for c in checks],
        "summary": verdict.get("summary"),
        "stderr_tail": (res.get("stderr") or "")[-500:],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", action="append", choices=sorted(TASKS.keys()))
    args = ap.parse_args()
    tasks = args.task or list(TASKS.keys())

    results = []
    for task in tasks:
        cfg = TASKS[task]
        good = cfg["good"]
        if not (good / "main.py").exists():
            print(f"[{task}] SKIP: no good solution at {good}")
            continue
        print(f"[{task}] good solution...")
        r = check_one(task, "good", good, expect_pass=True)
        results.append((task, r))
        status = "OK" if r["ok"] else "BAD"
        print(f"  {status}: passed={r['passed']} summary={r.get('summary')}")
        if not r["ok"]:
            print(f"    failed_checks={r['failed_checks']}")
            if r["stderr_tail"]:
                print(f"    stderr: {r['stderr_tail']}")

        mutants_dir = cfg["mutants"]
        mutants = sorted(mutants_dir.glob("*.py")) if mutants_dir.exists() else []
        expectations = cfg.get("mutant_expectations", {})
        good_check_names = set(r.get("check_names") or [])
        integrity_errors = validate_expectations([m.stem for m in mutants], expectations, good_check_names)
        for msg in integrity_errors:
            print(f"  BAD: {msg}")
            results.append((task, {"name": "__expectations__", "expect_pass": False, "passed": False, "ok": False, "reason_ok": False,
                                   "expected_fail_checks": [], "exit_code": 2, "failed_checks": [msg], "summary": msg, "stderr_tail": ""}))
        for m in mutants:
            expected_fail_checks = expectations.get(m.stem)
            if expected_fail_checks is None:
                continue
            # Each mutant is a single file; create a temp solution dir view.
            mdir = Path(tempfile.mkdtemp(prefix="bench-mutant-"))
            try:
                shutil.copy2(m, mdir / "main.py")
                print(f"[{task}] mutant {m.stem}...")
                r = check_one(task, m.stem, mdir, expect_pass=False, expected_fail_checks=expected_fail_checks)
                results.append((task, r))
                status = "OK" if r["ok"] else "BAD"
                print(f"  {status}: passed={r['passed']} summary={r.get('summary')}")
                if not r["ok"]:
                    print(f"    expected_any_of={r.get('expected_fail_checks')}")
                    print(f"    failed_checks={r['failed_checks']}")
                    if r["stderr_tail"]:
                        print(f"    stderr: {r['stderr_tail']}")
            finally:
                shutil.rmtree(mdir, ignore_errors=True)

    bad = [r for _, r in results if not r["ok"]]
    print(f"\n== {len(results) - len(bad)}/{len(results)} checks OK ==")
    if bad:
        print("Failures:")
        for task, r in [(t, r) for t, r in results if not r["ok"]]:
            print(f"- {task}/{r['name']}: expect_pass={r['expect_pass']} passed={r['passed']} failed_checks={r['failed_checks']}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
