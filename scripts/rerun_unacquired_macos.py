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
from typing import Any

MACOS_JOB_NAME = "Update compatibility (macos-latest)"
UNACQUIRED_MARK = "not acquired by Runner of type hosted"
MAX_ATTEMPTS = 5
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
            with urllib.request.urlopen(request) as response:
                payload = response.read()
                if not payload:
                    return None
                return json.loads(payload.decode("utf-8"))
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            raise GitHubAPIError(
                f"{method} {path} failed with HTTP {error.code}: {detail}"
            ) from error

    def get_run(self, run_id: int) -> dict[str, Any]:
        return self._request("GET", f"/repos/{self.repository}/actions/runs/{run_id}")

    def list_jobs(self, run_id: int, attempt: int) -> list[dict[str, Any]]:
        jobs: list[dict[str, Any]] = []
        page = 1
        while True:
            payload = self._request(
                "GET",
                f"/repos/{self.repository}/actions/runs/{run_id}/attempts/{attempt}/jobs",
                {"per_page": 100, "page": page},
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


def decide_rerun(
    run: dict[str, Any],
    jobs: list[dict[str, Any]],
    annotations_by_job: dict[int, list[dict[str, Any]]],
    sibling_runs: list[dict[str, Any]],
    *,
    max_attempts: int = MAX_ATTEMPTS,
) -> tuple[bool, str, int | None]:
    """Return whether to rerun, the reason, and the macOS job id."""
    if run.get("status") != "completed":
        return False, "run is still in progress", None
    if run.get("conclusion") != "failure":
        return False, f"run conclusion is {run.get('conclusion')}", None
    attempt = int(run.get("run_attempt") or 1)
    if attempt >= max_attempts:
        return False, f"run attempt {attempt} reached the retry limit", None
    if newer_run_exists(sibling_runs, run):
        return False, "a newer run already replaced this one", None

    macos_jobs = [job for job in jobs if job.get("name") == MACOS_JOB_NAME]
    if not macos_jobs:
        return False, "macOS compatibility job did not run", None
    if len(macos_jobs) != 1:
        return False, "expected exactly one macOS compatibility job", None

    macos_job = macos_jobs[0]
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


def inspect_run(
    client: GitHubClient, run_id: int, attempt: int | None = None
) -> tuple[
    dict[str, Any],
    list[dict[str, Any]],
    dict[int, list[dict[str, Any]]],
    list[dict[str, Any]],
]:
    run = client.get_run(run_id)
    run_attempt = int(attempt or run.get("run_attempt") or 1)
    jobs = client.list_jobs(run_id, run_attempt)
    annotations_by_job = {
        int(job["id"]): client.annotations(int(job["id"]))
        for job in jobs
        if job.get("name") == MACOS_JOB_NAME
    }
    sibling_runs = client.list_workflow_runs(
        int(run["workflow_id"]),
        str(run["event"]),
        str(run["head_branch"]),
    )
    return run, jobs, annotations_by_job, sibling_runs


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", type=int, required=True)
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

    run, jobs, annotations_by_job, sibling_runs = inspect_run(
        client, args.run_id, args.attempt
    )
    should_rerun, reason, job_id = decide_rerun(
        run,
        jobs,
        annotations_by_job,
        sibling_runs,
        max_attempts=args.max_attempts,
    )
    print(reason)
    if not should_rerun or job_id is None:
        return 0
    if args.dry_run:
        print(f"dry-run: would rerun job {job_id}")
        return 0
    client.rerun_job(job_id)
    print(f"reran job {job_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
