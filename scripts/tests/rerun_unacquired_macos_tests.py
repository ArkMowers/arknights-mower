"""Decide when CI should rerun a macOS job that never received a runner."""

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import rerun_unacquired_macos as rerun  # noqa: E402

WORKFLOW_PATH = ROOT / ".github/workflows/rerun-unacquired-macos.yml"
CI_WORKFLOW_PATH = ROOT / ".github/workflows/format-check-and-test.yml"


def load_workflow(path: Path) -> dict:
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    workflow["on"] = workflow.pop(True, workflow.get("on"))
    return workflow


def macos_job(**overrides):
    job = {
        "id": 11,
        "name": rerun.MACOS_JOB_NAME,
        "status": "completed",
        "conclusion": "cancelled",
        "runner_id": 0,
        "runner_name": "",
        "steps": [],
        "run_attempt": 1,
    }
    job.update(overrides)
    return job


def other_job(name, conclusion="success"):
    return {
        "id": 12,
        "name": name,
        "status": "completed",
        "conclusion": conclusion,
        "runner_id": 1,
        "runner_name": "GitHub Actions 1",
        "steps": [{"name": "run"}],
    }


def failed_run(**overrides):
    run = {
        "id": 100,
        "status": "completed",
        "conclusion": "failure",
        "run_attempt": 1,
        "event": "push",
        "head_branch": "alpha",
        "head_sha": "abc123",
        "head_repository": {"id": 7},
        "workflow_id": 55,
        "created_at": "2026-12-27T12:00:00Z",
    }
    run.update(overrides)
    return run


UNACQUIRED = [
    {
        "message": "The job was not acquired by Runner of type hosted even after multiple attempts"
    }
]


def eligible_client(run=None, jobs=None):
    client = Mock()
    run = failed_run() if run is None else run
    client.get_run.return_value = run
    client.list_latest_jobs.return_value = (
        [macos_job(), other_job("Update compatibility (ubuntu-latest)")]
        if jobs is None
        else jobs
    )
    client.annotations.return_value = UNACQUIRED
    client.list_workflow_runs.return_value = [run]
    return client


class DecideRerunTests(unittest.TestCase):
    def decide(
        self, run=None, jobs=None, annotations=None, siblings=None, pulls=None, **kwargs
    ):
        run = failed_run() if run is None else run
        jobs = (
            [macos_job(), other_job("Update compatibility (ubuntu-latest)")]
            if jobs is None
            else jobs
        )
        annotations = {11: UNACQUIRED} if annotations is None else annotations
        siblings = [run] if siblings is None else siblings
        return rerun.decide_rerun(
            run, jobs, annotations, siblings, pulls=pulls, **kwargs
        )

    def test_reruns_when_macos_never_acquired_a_runner(self):
        should, reason, job_id = self.decide()
        self.assertTrue(should)
        self.assertEqual(job_id, 11)
        self.assertIn("never acquired", reason)

    def test_keeps_real_macos_test_failures(self):
        jobs = [
            macos_job(
                conclusion="failure",
                runner_id=9,
                runner_name="GitHub Actions 9",
                steps=[{"name": "Run native update and resource regressions"}],
            ),
            other_job("Update compatibility (ubuntu-latest)"),
        ]
        should, reason, job_id = self.decide(jobs=jobs, annotations={11: []})
        self.assertFalse(should)
        self.assertIsNone(job_id)
        self.assertIn("other than a missing runner", reason)

    def test_ignores_cancelled_macos_job_that_already_started(self):
        jobs = [
            macos_job(
                runner_id=9,
                runner_name="GitHub Actions 9",
                steps=[{"name": "Checkout"}],
            )
        ]
        should, _, job_id = self.decide(jobs=jobs)
        self.assertFalse(should)
        self.assertIsNone(job_id)

    def test_requires_the_unacquired_annotation(self):
        should, _, job_id = self.decide(annotations={11: [{"message": "cancelled"}]})
        self.assertFalse(should)
        self.assertIsNone(job_id)

    def test_does_not_hide_failures_in_other_jobs(self):
        jobs = [
            macos_job(),
            other_job("Update compatibility (windows-latest)", conclusion="failure"),
        ]
        should, reason, job_id = self.decide(jobs=jobs)
        self.assertFalse(should)
        self.assertIsNone(job_id)
        self.assertIn("windows-latest", reason)

    def test_latest_jobs_keep_a_carried_forward_failure(self):
        jobs = [
            macos_job(id=21, run_attempt=2),
            other_job("Update compatibility (windows-latest)", conclusion="failure"),
        ]
        should, reason, job_id = self.decide(
            run=failed_run(run_attempt=2),
            jobs=jobs,
            annotations={21: UNACQUIRED},
        )
        self.assertFalse(should)
        self.assertIsNone(job_id)
        self.assertIn("windows-latest", reason)

    def test_rejects_a_macos_job_from_an_older_attempt(self):
        should, reason, job_id = self.decide(
            run=failed_run(run_attempt=2),
            jobs=[macos_job(run_attempt=1)],
        )
        self.assertFalse(should)
        self.assertIsNone(job_id)
        self.assertIn("latest attempt", reason)

    def test_stops_after_the_attempt_limit(self):
        should, reason, job_id = self.decide(run=failed_run(run_attempt=5))
        self.assertFalse(should)
        self.assertIsNone(job_id)
        self.assertIn("retry limit", reason)

    def test_skips_a_run_replaced_by_a_newer_one(self):
        current = failed_run()
        newer = failed_run(id=101, conclusion="success")
        should, reason, job_id = self.decide(run=current, siblings=[newer, current])
        self.assertFalse(should)
        self.assertIsNone(job_id)
        self.assertIn("newer run", reason)

    def test_skips_successful_and_cancelled_runs(self):
        for conclusion in ("success", "cancelled"):
            with self.subTest(conclusion=conclusion):
                should, _, job_id = self.decide(run=failed_run(conclusion=conclusion))
                self.assertFalse(should)
                self.assertIsNone(job_id)

    def test_skipped_jobs_do_not_block_rerun(self):
        jobs = [
            macos_job(),
            other_job("Frontend tests and build", conclusion="skipped"),
        ]
        should, _, job_id = self.decide(jobs=jobs)
        self.assertTrue(should)
        self.assertEqual(job_id, 11)

    def test_skips_a_run_without_a_head_branch(self):
        should, reason, job_id = self.decide(run=failed_run(head_branch=None))
        self.assertFalse(should)
        self.assertIsNone(job_id)
        self.assertIn("head branch", reason)

    def test_skips_a_merged_pull_request_run(self):
        run = failed_run(event="pull_request", head_branch="topic", head_sha="abc123")
        pulls = [
            {
                "number": 2398,
                "state": "closed",
                "head": {"sha": "abc123", "ref": "topic"},
            }
        ]
        should, reason, job_id = self.decide(run=run, pulls=pulls)
        self.assertFalse(should)
        self.assertIsNone(job_id)
        self.assertIn("closed", reason)

    def test_reruns_an_open_pull_request_whose_head_still_matches(self):
        run = failed_run(event="pull_request", head_branch="topic", head_sha="abc123")
        pulls = [
            {
                "number": 12,
                "state": "open",
                "head": {"sha": "abc123", "ref": "topic"},
            }
        ]
        should, _, job_id = self.decide(run=run, pulls=pulls)
        self.assertTrue(should)
        self.assertEqual(job_id, 11)

    def test_skips_a_pull_request_whose_head_was_replaced(self):
        run = failed_run(event="pull_request", head_branch="topic", head_sha="abc123")
        pulls = [
            {
                "number": 12,
                "state": "open",
                "head": {"sha": "def456", "ref": "topic"},
            }
        ]
        should, reason, job_id = self.decide(run=run, pulls=pulls)
        self.assertFalse(should)
        self.assertIsNone(job_id)
        self.assertIn("replaced", reason)

    def test_skips_a_pull_request_run_when_the_pull_request_cannot_be_confirmed(self):
        run = failed_run(event="pull_request", head_branch="topic", head_sha="abc123")
        should, reason, job_id = self.decide(run=run, pulls=[])
        self.assertFalse(should)
        self.assertIsNone(job_id)
        self.assertIn("could not be confirmed", reason)


class RetryWorkflowContractTests(unittest.TestCase):
    def test_retry_workflow_watches_ci_and_never_checks_out_the_triggering_head(self):
        workflow = load_workflow(WORKFLOW_PATH)
        ci_name = load_workflow(CI_WORKFLOW_PATH)["name"]
        trigger = workflow["on"]["workflow_run"]
        self.assertEqual(trigger["workflows"], [ci_name])
        self.assertEqual(trigger["types"], ["completed"])
        self.assertEqual(workflow["on"]["schedule"][0]["cron"], "7,27,47 * * * *")
        self.assertEqual(workflow["permissions"]["actions"], "write")
        self.assertEqual(workflow["permissions"]["checks"], "read")
        self.assertEqual(workflow["permissions"]["pull-requests"], "read")
        job = workflow["jobs"]["rerun"]
        self.assertEqual(job["runs-on"], "ubuntu-latest")
        checkout = next(
            step for step in job["steps"] if step.get("uses") == "actions/checkout@v4"
        )
        self.assertNotIn("ref", checkout.get("with") or {})
        self.assertFalse((checkout.get("with") or {}).get("persist-credentials", True))
        commands = "\n".join(step.get("run", "") for step in job["steps"])
        self.assertIn("scripts/rerun_unacquired_macos.py", commands)
        self.assertIn("--sweep", commands)
        self.assertNotIn("workflow_run.head_sha", str(workflow))
        self.assertIn("run_attempt < 5", job["if"])

    def test_cli_reruns_only_when_decision_allows_it(self):
        client = eligible_client()
        self.assertEqual(rerun.main(["--run-id", "100"], client=client), 0)
        client.rerun_job.assert_called_once_with(11)

        client.rerun_job.reset_mock()
        client.list_latest_jobs.return_value = [
            macos_job(
                conclusion="failure",
                runner_id=3,
                runner_name="GitHub Actions 3",
                steps=[{"name": "tests"}],
            )
        ]
        client.annotations.return_value = []
        self.assertEqual(rerun.main(["--run-id", "100"], client=client), 0)
        client.rerun_job.assert_not_called()

        client.rerun_job.reset_mock()
        client.list_latest_jobs.return_value = [
            macos_job(),
            other_job("Update compatibility (ubuntu-latest)"),
        ]
        client.annotations.return_value = UNACQUIRED
        self.assertEqual(rerun.main(["--run-id", "100", "--dry-run"], client=client), 0)
        client.rerun_job.assert_not_called()

    def test_cli_skips_a_stale_event_attempt(self):
        client = eligible_client(run=failed_run(run_attempt=2))
        self.assertEqual(
            rerun.main(["--run-id", "100", "--attempt", "1"], client=client), 0
        )
        client.rerun_job.assert_not_called()
        client.list_latest_jobs.assert_not_called()

    def test_cli_rechecks_the_run_before_rerunning(self):
        client = eligible_client()
        client.get_run.side_effect = [
            failed_run(),
            failed_run(status="queued", conclusion=None, run_attempt=2),
        ]
        self.assertEqual(rerun.main(["--run-id", "100"], client=client), 0)
        client.rerun_job.assert_not_called()

    def test_sweep_reruns_only_recent_failed_runs(self):
        recent = failed_run(created_at="2026-12-27T12:00:00Z")
        old = failed_run(id=90, created_at="2026-12-26T12:00:00Z")
        client = eligible_client(run=recent)
        client.list_failed_ci_runs.return_value = [recent, old]
        client.get_run.side_effect = lambda run_id: recent if run_id == 100 else old
        now = datetime(2026, 12, 27, 13, 0, tzinfo=timezone.utc)
        self.assertEqual(
            rerun.sweep_failed_runs(client, dry_run=False, max_attempts=5, now=now),
            0,
        )
        client.rerun_job.assert_called_once_with(11)
        fetched = [call.args[0] for call in client.get_run.call_args_list]
        self.assertEqual(fetched, [100, 100])

    def test_sweep_skips_a_merged_pull_request_run(self):
        run = failed_run(
            event="pull_request",
            head_branch="topic",
            head_sha="abc123",
            created_at="2026-12-27T12:00:00Z",
        )
        client = eligible_client(run=run)
        client.list_failed_ci_runs.return_value = [run]
        client.list_pulls_for_commit.return_value = [
            {
                "number": 2398,
                "state": "closed",
                "head": {"sha": "abc123", "ref": "topic"},
            }
        ]
        now = datetime(2026, 12, 27, 13, 0, tzinfo=timezone.utc)
        self.assertEqual(
            rerun.sweep_failed_runs(client, dry_run=False, max_attempts=5, now=now),
            0,
        )
        client.rerun_job.assert_not_called()
        client.list_pulls_for_commit.assert_called_with("abc123")


if __name__ == "__main__":
    unittest.main()
