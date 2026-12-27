#!/usr/bin/env python3
"""Rerun the macOS compatibility job when GitHub never assigned a runner."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

MACOS_JOB_NAME = "Update compatibility (macos-latest)"
CI_WORKFLOW_FILE = "format-check-and-test.yml"
UNACQUIRED_MARK = "not acquired by Runner of type hosted"
MAX_ATTEMPTS = 5
SWEEP_MAX_AGE = timedelta(hours=12)
REQUEST_TIMEOUT = 30
API_ROOT = "https://api.github.com"
API_VERSION = "2022-11-28"


class GitHubAPIError(RuntimeError):
    """Raised when the GitHub API returns an unexpected response."""


class GitHubClient:
    def __init__(self, repository: str, token: str) -> None:
        if "/" not in repository:
            raise ValueError("repository must be owner/name")
        self.repository = repository
        self.token = token

    def _request(
        self, method: str, path: str, query: dict[str, Any] | None = None
    ) -> Any:
        url = f"{API_ROOT}{path}"
        if query:
            url = f"{url}?{urllib.parse.urlencode(query)}"
        request = urllib.request.Request(
            url,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "X-GitHub-Api-Version": API_VERSION,
                "User-Agent": "arknights-mower-rerun-unacquired-macos",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
                payload = response.read()
                if not payload:
                    return None
                return json.loads(payload.decode("utf-8"))
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            raise GitHubAPIError(
                f"{method} {path} failed with HTTP {error.code}: {detail}"
            ) from error
        except OSError as error:
            raise GitHubAPIError(f"{method} {path} failed: {error}") from error

    def get_run(self, run_id: int) -> dict[str, Any]:
        return self._request("GET", f"/repos/{self.repository}/actions/runs/{run_id}")

    def list_latest_jobs(self, run_id: int) -> list[dict[str, Any]]:
        jobs: list[dict[str, Any]] = []
        page = 1
        while True:
            payload = self._request(
                "GET",
                f"/repos/{self.repository}/actions/runs/{run_id}/jobs",
                {"filter": "latest", "per_page": 100, "page": page},
            )
            batch = payload.get("jobs") or []
            jobs.extend(batch)
            if len(batch) < 100:
                return jobs
            page += 1

    def annotations(self, job_id: int) -> list[dict[str, Any]]:
        payload = self._request(
            "GET",
            f"/repos/{self.repository}/check-runs/{job_id}/annotations",
            {"per_page": 100},
        )
        return payload if isinstance(payload, list) else []

    def list_workflow_runs(
        self, workflow_id: int, event: str, branch: str
    ) -> list[dict[str, Any]]:
        payload = self._request(
            "GET",
            f"/repos/{self.repository}/actions/workflows/{workflow_id}/runs",
            {"event": event, "branch": branch, "per_page": 50},
        )
        return payload.get("workflow_runs") or []

    def list_pulls_for_commit(self, sha: str) -> list[dict[str, Any]]:
        pulls: list[dict[str, Any]] = []
        page = 1
        while True:
            payload = self._request(
                "GET",
                f"/repos/{self.repository}/commits/{sha}/pulls",
                {"per_page": 100, "page": page},
            )
            batch = payload if isinstance(payload, list) else []
            pulls.extend(batch)
            if len(batch) < 100:
                return pulls
            page += 1

    def list_failed_ci_runs(self) -> list[dict[str, Any]]:
        runs: list[dict[str, Any]] = []
        page = 1
        while page <= 4:
            payload = self._request(
                "GET",
                f"/repos/{self.repository}/actions/workflows/{CI_WORKFLOW_FILE}/runs",
                {"status": "failure", "per_page": 50, "page": page},
            )
            batch = payload.get("workflow_runs") or []
            runs.extend(batch)
            if len(batch) < 50:
                return runs
            page += 1
        return runs

    def rerun_job(self, job_id: int) -> None:
        self._request("POST", f"/repos/{self.repository}/actions/jobs/{job_id}/rerun")


def annotation_messages(annotations: list[dict[str, Any]]) -> list[str]:
    return [str(item.get("message") or "") for item in annotations]


def is_unacquired_macos_job(
    job: dict[str, Any], annotations: list[dict[str, Any]]
) -> bool:
    if job.get("name") != MACOS_JOB_NAME:
        return False
    if job.get("status") != "completed" or job.get("conclusion") != "cancelled":
        return False
    if job.get("runner_name") or job.get("runner_id"):
        return False
    if job.get("steps"):
        return False
    return any(
        UNACQUIRED_MARK in message for message in annotation_messages(annotations)
    )


def blocking_jobs(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    blocked = []
    for job in jobs:
        if job.get("name") == MACOS_JOB_NAME:
            continue
        conclusion = job.get("conclusion")
        if conclusion in {"success", "skipped"}:
            continue
        blocked.append(job)
    return blocked


def newer_run_exists(runs: list[dict[str, Any]], current: dict[str, Any]) -> bool:
    current_repo = (current.get("head_repository") or {}).get("id")
    for run in runs:
        if run.get("id") == current.get("id"):
            continue
        if run.get("event") != current.get("event"):
            continue
        if run.get("head_branch") != current.get("head_branch"):
            continue
        other_repo = (run.get("head_repository") or {}).get("id")
        if current_repo is not None and other_repo != current_repo:
            continue
        if int(run.get("id") or 0) > int(current.get("id") or 0):
            return True
    return False


def parse_github_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def run_is_recent(run: dict[str, Any], now: datetime) -> bool:
    created = run.get("created_at")
    if not created:
        return False
    return now - parse_github_time(str(created)) <= SWEEP_MAX_AGE


def pull_request_retry_block(
    run: dict[str, Any], pulls: list[dict[str, Any]] | None
) -> str | None:
    if run.get("event") != "pull_request":
        return None
    head_sha = run.get("head_sha")
    if not head_sha or pulls is None:
        return "associated pull request could not be confirmed"
    matching = [
        pull for pull in pulls if ((pull.get("head") or {}).get("sha")) == head_sha
    ]
    if any(pull.get("state") == "open" for pull in matching):
        return None
    if any(pull.get("state") == "open" for pull in pulls):
        return "pull request head was replaced"
    if matching or pulls:
        return "pull request is closed"
    return "associated pull request could not be confirmed"


def decide_rerun(
    run: dict[str, Any],
    jobs: list[dict[str, Any]],
    annotations_by_job: dict[int, list[dict[str, Any]]],
    sibling_runs: list[dict[str, Any]],
    *,
    max_attempts: int = MAX_ATTEMPTS,
    pulls: list[dict[str, Any]] | None = None,
) -> tuple[bool, str, int | None]:
    """Return whether to rerun, the reason, and the macOS job id."""
    if run.get("status") != "completed":
        return False, "run is still in progress", None
    if run.get("conclusion") != "failure":
        return False, f"run conclusion is {run.get('conclusion')}", None
    if not run.get("head_branch"):
        return False, "run has no head branch", None
    attempt = int(run.get("run_attempt") or 1)
    if attempt >= max_attempts:
        return False, f"run attempt {attempt} reached the retry limit", None
    if newer_run_exists(sibling_runs, run):
        return False, "a newer run already replaced this one", None
    pull_block = pull_request_retry_block(run, pulls)
    if pull_block:
        return False, pull_block, None

    macos_jobs = [job for job in jobs if job.get("name") == MACOS_JOB_NAME]
    if not macos_jobs:
        return False, "macOS compatibility job did not run", None
    if len(macos_jobs) != 1:
        return False, "expected exactly one macOS compatibility job", None

    macos_job = macos_jobs[0]
    job_attempt = macos_job.get("run_attempt")
    if job_attempt is not None and int(job_attempt) != attempt:
        return False, "macOS job is not from the latest attempt", None
    job_id = int(macos_job["id"])
    annotations = annotations_by_job.get(job_id, [])
    if not is_unacquired_macos_job(macos_job, annotations):
        return False, "macOS job ended for a reason other than a missing runner", None

    blocked = blocking_jobs(jobs)
    if blocked:
        names = ", ".join(
            f"{job.get('name')}={job.get('conclusion')}" for job in blocked
        )
        return False, f"other jobs did not succeed: {names}", None
    return True, "macOS job never acquired a hosted runner", job_id


def inspect_latest(
    client: GitHubClient, run: dict[str, Any]
) -> tuple[
    list[dict[str, Any]],
    dict[int, list[dict[str, Any]]],
    list[dict[str, Any]],
]:
    jobs = client.list_latest_jobs(int(run["id"]))
    annotations_by_job = {
        int(job["id"]): client.annotations(int(job["id"]))
        for job in jobs
        if job.get("name") == MACOS_JOB_NAME
    }
    branch = run.get("head_branch")
    if not branch:
        return jobs, annotations_by_job, []
    sibling_runs = client.list_workflow_runs(
        int(run["workflow_id"]),
        str(run["event"]),
        str(branch),
    )
    return jobs, annotations_by_job, sibling_runs


def evaluate_run(
    client: GitHubClient,
    run_id: int,
    attempt: int | None,
    max_attempts: int,
) -> tuple[bool, str, int | None]:
    run = client.get_run(run_id)
    latest_attempt = int(run.get("run_attempt") or 1)
    if attempt is not None and int(attempt) != latest_attempt:
        return False, "event attempt is stale", None
    jobs, annotations_by_job, sibling_runs = inspect_latest(client, run)
    pulls = None
    if run.get("event") == "pull_request" and run.get("head_sha"):
        pulls = client.list_pulls_for_commit(str(run["head_sha"]))
    return decide_rerun(
        run,
        jobs,
        annotations_by_job,
        sibling_runs,
        max_attempts=max_attempts,
        pulls=pulls,
    )


def rerun_if_needed(
    client: GitHubClient,
    run_id: int,
    *,
    attempt: int | None,
    dry_run: bool,
    max_attempts: int,
) -> int:
    should_rerun, reason, job_id = evaluate_run(client, run_id, attempt, max_attempts)
    print(reason)
    if not should_rerun or job_id is None:
        return 0
    if dry_run:
        print(f"dry-run: would rerun job {job_id}")
        return 0
    should_rerun, reason, fresh_job_id = evaluate_run(
        client, run_id, attempt, max_attempts
    )
    if not should_rerun or fresh_job_id != job_id:
        print(reason if not should_rerun else "run changed before rerun")
        return 0
    client.rerun_job(job_id)
    print(f"reran job {job_id}")
    return 0


def sweep_failed_runs(
    client: GitHubClient,
    *,
    dry_run: bool,
    max_attempts: int,
    now: datetime | None = None,
) -> int:
    checked_at = now or datetime.now(timezone.utc)
    for run in client.list_failed_ci_runs():
        if not run_is_recent(run, checked_at):
            continue
        run_id = int(run["id"])
        print(f"run {run_id}")
        rerun_if_needed(
            client,
            run_id,
            attempt=None,
            dry_run=dry_run,
            max_attempts=max_attempts,
        )
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--run-id", type=int)
    target.add_argument("--sweep", action="store_true")
    parser.add_argument("--attempt", type=int)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--max-attempts",
        type=int,
        default=int(os.environ.get("MAX_ATTEMPTS", MAX_ATTEMPTS)),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None, client: GitHubClient | None = None) -> int:
    args = parse_args(argv)
    if client is None:
        repository = os.environ.get("GITHUB_REPOSITORY", "")
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
        if not repository or not token:
            print("GITHUB_REPOSITORY and GITHUB_TOKEN are required", file=sys.stderr)
            return 2
        client = GitHubClient(repository, token)

    if args.sweep:
        return sweep_failed_runs(
            client,
            dry_run=args.dry_run,
            max_attempts=args.max_attempts,
        )
    return rerun_if_needed(
        client,
        args.run_id,
        attempt=args.attempt,
        dry_run=args.dry_run,
        max_attempts=args.max_attempts,
    )


if __name__ == "__main__":
    sys.exit(main())
