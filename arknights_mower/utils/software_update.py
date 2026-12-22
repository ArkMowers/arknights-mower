"""Release discovery, upload validation and detached update job submission."""

import hashlib
import importlib.util
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from threading import RLock, Thread, current_thread
from urllib.parse import quote
from uuid import uuid4

import requests

from arknights_mower import __version__
from arknights_mower.utils import github_download, network_settings
from arknights_mower.utils import update_runtime as runtime
from arknights_mower.utils.path import get_path
from arknights_mower.utils.software_update_worker import (
    MAX_PACKAGE_BYTES,
    SourceChangesError,
    require_clean_source,
)

REPO = "ArkMowers/arknights-mower"
OTA_REPO = "ArkMowers/MowerRelease"
API = f"https://api.github.com/repos/{REPO}"
RELEASES_URL = f"https://github.com/{REPO}/releases"
OTA_RELEASES_URL = f"https://github.com/{OTA_REPO}/releases"
OTA_INDEX_URL = f"https://raw.githubusercontent.com/{OTA_REPO}/main/version"
CHANNELS = [
    {
        "value": "stable",
        "label": "正式版",
        "description": "跟随 GitHub 标记为 Latest 的正式 Release，适合希望减少变动的日常使用者。",
    },
    {
        "value": "beta",
        "label": "公测版",
        "description": "接收公测版和更新的正式版，提前体验修复和功能，可能存在不稳定行为。",
    },
    {
        "value": "dev",
        "label": "开发版",
        "description": "安装版接收 Windows x64 Nightly、更新的公测版和正式版；源码部署通过 Git 跟随所选分支。开发版可能不稳定。",
    },
]
VERSION_RE = re.compile(
    r"^v?(\d+)\.(\d+)\.(\d+)(?:-(alpha|beta|rc)\.(\d+)(?:\.g([0-9a-f]{8}))?)?(?:\+.*)?$"
)
NIGHTLY_RE = re.compile(r"-alpha\.\d+\.g[0-9a-f]{8}(?:\+.*)?$")


def is_nightly(value):
    return bool(NIGHTLY_RE.search(value))


_checks = {}
_auto_check_lock = RLock()
_auto_check_thread = None
_auto_check_revision = 0


def remember_check(plan):
    # A branch preview must not invalidate an update checked in another tab.
    for key, previous in list(_checks.items()):
        if time.time() - previous["created_at"] > 1800:
            _checks.pop(key, None)
    while len(_checks) >= 32:
        _checks.pop(next(iter(_checks)), None)
    check_id = uuid4().hex
    _checks[check_id] = plan
    return check_id


def normalize_source_ref(value):
    if not isinstance(value, str):
        raise ValueError("请填写分支、提交 SHA 或 tag")
    value = value.strip()
    if (
        not value
        or len(value) > 255
        or value.startswith(("-", "/", "."))
        or any(
            ord(char) <= 32 or ord(char) == 127 or char in "~^:?*[\\" for char in value
        )
        or any(part in value for part in ("..", "//", "@{"))
        or any(
            part.startswith(".") or part.endswith((".", ".lock"))
            for part in value.split("/")
        )
        or value.endswith("/")
        or value == "@"
    ):
        raise ValueError("请填写有效的分支、提交 SHA 或 tag，不接受 URL 或 Git 命令")
    return value


def settings_path():
    key = hashlib.sha256(os.fsencode(runtime.state_dir().resolve())).hexdigest()[:20]
    return get_path("@app/config/software-update", space="") / f"{key}.json"


def get_settings():
    destination = settings_path()
    legacy = runtime.state_dir() / "settings.json"
    if not destination.exists() and legacy.is_file():
        with runtime.supervision_lock(
            runtime.state_dir() / "settings-migration", timeout=5
        ):
            if not destination.exists() and legacy.is_file():
                destination.parent.mkdir(parents=True, exist_ok=True)
                os.replace(legacy, destination)
    saved = runtime.read_json(destination, {}, preserve_on_permission_error=True)
    return {
        "channel": saved.get(
            "channel",
            "dev"
            if is_nightly(__version__)
            else "beta"
            if "-" in __version__
            else "stable",
        ),
        "background": saved.get("background", False),
        "auto_check": saved.get("auto_check", False),
        "auto_update": saved.get("auto_update", False),
        "source_branch": saved.get("source_branch", "alpha"),
        "source_remote": saved.get("source_remote", "origin"),
        "source_remote_history": saved.get("source_remote_history", []),
    }


def save_settings(data):
    if not isinstance(data, dict):
        raise ValueError("请提供软件更新设置")
    settings = get_settings()
    for key in ("background", "auto_check", "auto_update"):
        if key in data:
            if not isinstance(data[key], bool):
                raise ValueError("更新开关必须是布尔值")
            settings[key] = data[key]
    if "channel" in data:
        if data["channel"] not in {item["value"] for item in CHANNELS}:
            raise ValueError("未知更新渠道")
        settings["channel"] = data["channel"]
    if settings["auto_update"]:
        settings["auto_check"] = True
    with runtime.submission_lock(runtime.state_dir()):
        runtime.write_json(settings_path(), settings)
    return {"ok": True, "settings": settings}


def automatic_check_key(settings):
    return {
        key: settings[key]
        for key in (
            "channel",
            "source_branch",
            "source_remote",
            "auto_check",
            "auto_update",
        )
    }


def running_trade_order(mower_thread):
    """仅保护正在执行的跑单和原班恢复，队列中的预约不阻塞更新。"""
    from arknights_mower.__main__ import base_scheduler
    from arknights_mower.utils.scheduler_task import TaskTypes

    return bool(
        mower_thread
        and mower_thread.is_alive()
        and base_scheduler is not None
        and not base_scheduler.sleeping
        and getattr(getattr(base_scheduler, "task", None), "type", None)
        == TaskTypes.RUN_ORDER
    )


def instance_idle(server):
    from arknights_mower.__main__ import base_scheduler
    from arknights_mower.utils.maa_backup import maa_in_use

    running = bool(server.mower_thread and server.mower_thread.is_alive())
    return not (
        (running and (base_scheduler is None or base_scheduler.sleeping is not True))
        or server._performance_test_status()["status"] == "running"
        or server.maa_check_job["status"] == "running"
        or server._job_running(server.maa_update_job)
        or server._job_running(server.maa_resource_update_job)
        or server.resource_update.running()
        or server.configuration_test_active_requests > 0
        or server.device_operation_active_requests > 0
        or server.chat_active_requests > 0
        or server._recycling_reports_running()
        or server._configuration_recovery_pending()
        or maa_in_use()
    )


def check_on_launch():
    """One installation checks once when several instances start together."""
    from arknights_mower.utils import config

    if not config.updates_enabled:
        return True
    settings = get_settings()
    if not settings["auto_check"]:
        return True
    state = runtime.state_dir()
    try:
        with runtime.submission_lock(state):
            if runtime.active_job(state):
                return False
            if settings["auto_update"] and not runtime.automatic_update_idle(
                runtime.instances(state)
            ):
                return True
            previous = runtime.read_json(state / "auto-check.json", {})
            key = automatic_check_key(settings)
            if (
                previous.get("settings") == key
                and time.time() - previous.get("started_at", 0) < 60
            ):
                return True
            runtime.write_json(
                state / "auto-check.json", {"started_at": time.time(), "settings": key}
            )
        result = check(settings["channel"])
        current = get_settings()
        # A settings change while the request was in flight must not install an
        # obsolete channel or ignore a newly disabled automatic-update switch.
        completed = runtime.read_json(state / "status.json", {})
        recent_restart = (
            os.environ.get("MOWER_RESTART_JOB")
            and completed.get("id") == os.environ["MOWER_RESTART_JOB"]
            and completed.get("status") in {"succeeded", "failed", "cancelled"}
            and time.time() - completed.get("updated_at", 0) < 60
        )
        if (
            result["available"]
            and current["auto_update"]
            and automatic_check_key(current) == automatic_check_key(settings)
            and not recent_restart
        ):
            submitted = submit(
                result["check_id"], current["background"], automatic=True
            )
            if submitted.get("deferred") is True:
                with runtime.submission_lock(state):
                    (state / "auto-check.json").unlink(missing_ok=True)
    except Exception as error:
        runtime.write_json(
            state / "last-check.json",
            {
                "ok": False,
                "channel": settings["channel"],
                "message": "自动更新检查未完成：" + str(error),
                "checked_at": time.time(),
            },
        )
    return True


def request_auto_check():
    """Check on app entry or settings changes; coalesce simultaneous callers."""
    global _auto_check_thread, _auto_check_revision
    from arknights_mower.utils import config

    if not config.updates_enabled:
        return {"ok": True, "scheduled": False}
    if not get_settings()["auto_check"]:
        return {"ok": True, "scheduled": False}

    def run():
        global _auto_check_thread
        try:
            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                with _auto_check_lock:
                    revision = _auto_check_revision
                before = get_settings()
                completed = not before["auto_check"] or check_on_launch()
                with _auto_check_lock:
                    if (
                        completed
                        and revision == _auto_check_revision
                        and automatic_check_key(before)
                        == automatic_check_key(get_settings())
                    ):
                        # Clear under the same lock used by new requests, so a
                        # settings save cannot coalesce into an exiting worker.
                        _auto_check_thread = None
                        return
                time.sleep(0.5)
        except PermissionError as error:
            from arknights_mower.utils.log import logger

            logger.warning("自动检查软件更新失败：%s", error)
        finally:
            with _auto_check_lock:
                if _auto_check_thread is current_thread():
                    _auto_check_thread = None

    with _auto_check_lock:
        _auto_check_revision += 1
        if _auto_check_thread is None or not _auto_check_thread.is_alive():
            _auto_check_thread = Thread(
                target=run, name="mower-auto-update-check", daemon=True
            )
            _auto_check_thread.start()
    return {"ok": True, "scheduled": True}


def version_key(value):
    match = VERSION_RE.fullmatch(value)
    if not match:
        raise ValueError(f"无法识别版本号：{value}")
    major, minor, patch, stage, number, revision = match.groups()
    if revision and stage != "alpha":
        raise ValueError(f"无法识别版本号：{value}")
    return (
        int(major),
        int(minor),
        int(patch),
        {"alpha": 0, "beta": 1, "rc": 2, None: 3}[stage],
        int(number or 0),
        bool(revision),
    )


def platform_asset():
    system = {"win32": "windows", "darwin": "macos", "linux": "linux"}.get(sys.platform)
    arch = {"x86_64": "x64", "amd64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(
        platform.machine().lower()
    )
    if not system or not arch:
        raise ValueError("当前系统或架构没有受支持的 Release 安装包")
    return system, arch


validate_proxy = network_settings.normalize_http_proxy


def github(path, proxy="", *, repo=REPO):
    proxies = {"http": proxy, "https": proxy} if proxy else None
    response = github_download.request_github(
        requests,
        "get",
        f"https://api.github.com/repos/{repo}" + path,
        timeout=30,
        proxies=proxies,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "Mower-Software-Update",
        },
    )
    if response.status_code == 403:
        raise ValueError("GitHub API 暂时限流，请稍后重试，或手动上传 Release 安装包")
    response.raise_for_status()
    return response.json()


def source_commit_info(commit, repo=REPO):
    sha = commit.get("sha", "")
    if not isinstance(sha, str) or not re.fullmatch(r"[a-fA-F0-9]{40}", sha):
        raise ValueError("GitHub 返回的提交 SHA 无效")
    details = commit.get("commit", {})
    author = details.get("author") or {}
    return {
        "sha": sha.lower(),
        "message": details.get("message") or "无提交说明",
        "author": author.get("name") or "",
        "date": author.get("date") or "",
        "url": f"https://github.com/{repo}/commit/{sha.lower()}",
    }


def normalize_source_url(value):
    """Accept a GitHub repository URL or owner/repo, never Git command syntax."""
    if not isinstance(value, str) or len(value) > 512:
        raise ValueError("请填写 GitHub 仓库地址或本地远端名称")
    value = value.strip()
    match = re.fullmatch(
        r"(?:(https://github\.com/|git@github\.com:|ssh://git@github\.com/))?"
        r"([A-Za-z0-9][A-Za-z0-9-]*)/([A-Za-z0-9_][A-Za-z0-9_.-]*)/?",
        value,
        re.I,
    )
    if not match:
        raise ValueError(
            "请填写有效的 GitHub 仓库地址，不接受凭据、其他站点或 Git 命令"
        )
    prefix, owner, name = match.groups()
    name = name.removesuffix(".git")
    if not name or name in (".", ".."):
        raise ValueError("GitHub 仓库名称无效")
    repo = f"{owner}/{name}"
    url = (
        f"git@github.com:{repo}.git"
        if prefix and prefix.lower().startswith(("git@", "ssh://"))
        else f"https://github.com/{repo}.git"
    )
    return {"source_repo": repo, "source_url": url}


def resolve_source_remote(remote=None):
    if runtime.frozen():
        raise ValueError("远端仓库选择仅支持源码部署")
    remote = get_settings()["source_remote"] if remote is None else remote
    if not isinstance(remote, str) or not remote.strip():
        raise ValueError("请选择远端仓库或填写个人 fork 地址")
    remote = remote.strip()
    if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", remote):
        git = shutil.which("git", path=source_tool_path())
        if not git:
            raise ValueError("未找到 Git，请检查启动环境的 PATH")
        try:
            url = subprocess.check_output(
                [git, "remote", "get-url", remote],
                cwd=runtime.update_root(),
                text=True,
                encoding="utf-8",
                stderr=subprocess.PIPE,
                timeout=10,
                **runtime.hidden_console_options(),
            ).strip()
        except subprocess.CalledProcessError as error:
            raise ValueError(
                "所选本地远端不存在，请选择其他远端或填写 GitHub fork 地址"
            ) from error
    else:
        url = remote
    return {"source_remote": remote, **normalize_source_url(url)}


def source_remotes():
    """Only show defaults and addresses explicitly entered for this installation."""
    return [{"value": "origin", "label": "默认仓库"}] + [
        {"value": url, "label": url} for url in get_settings()["source_remote_history"]
    ]


def remember_source_remote(value):
    if runtime.frozen():
        raise ValueError("远端仓库选择仅支持源码部署")
    selected = normalize_source_url(value)
    url = selected["source_url"]
    with runtime.submission_lock(runtime.state_dir()):
        settings = get_settings()
        history = settings["source_remote_history"]
        settings["source_remote_history"] = [url] + [
            item for item in history if item.lower() != url.lower()
        ][:9]
        runtime.write_json(settings_path(), settings)
    return {"ok": True, **selected, "remotes": source_remotes()}


def source_repository():
    if runtime.frozen():
        raise ValueError("版本管理仅支持源码部署")
    root = runtime.update_root()
    git = shutil.which("git", path=source_tool_path())
    if not git or not (root / ".git").exists():
        raise ValueError("版本管理需要 Git 检出目录和 Git 工具")
    current = subprocess.check_output(
        [git, "rev-parse", "HEAD"],
        cwd=root,
        text=True,
        encoding="utf-8",
        timeout=10,
        **runtime.hidden_console_options(),
    ).strip()
    branch = subprocess.check_output(
        [git, "branch", "--show-current"],
        cwd=root,
        text=True,
        encoding="utf-8",
        timeout=10,
        **runtime.hidden_console_options(),
    ).strip()
    network_settings.apply_http_proxy()
    proxy = network_settings.get_effective_settings()["http_proxy"]
    return current, branch, proxy


def source_history(branch=None, remote=None):
    current, current_branch, proxy = source_repository()
    selected = resolve_source_remote(remote)
    repo = selected["source_repo"]
    branch = normalize_source_ref(
        github("", proxy, repo=repo)["default_branch"]
        if branch == ""
        else branch or get_settings()["source_branch"]
    )
    branches = []
    for page in range(1, 4):
        rows = github(f"/branches?per_page=100&page={page}", proxy, repo=repo)
        branches.extend(row["name"] for row in rows)
        if len(rows) < 100:
            break
    try:
        commits = github(
            "/commits?sha=" + quote(branch, safe="") + "&per_page=20", proxy, repo=repo
        )
    except requests.HTTPError as error:
        if error.response is not None and error.response.status_code in (404, 422):
            raise ValueError("远端分支不存在或没有可读取的提交") from error
        raise
    return {
        "ok": True,
        "branch": branch,
        "branches": branches,
        "current_branch": current_branch,
        "current_commit": current,
        "commits": [source_commit_info(commit, repo) for commit in commits],
        **selected,
    }


def check_source_version(reference, branch=None, remote=None):
    reference = normalize_source_ref(reference)
    branch = normalize_source_ref(branch or get_settings()["source_branch"])
    current, _, proxy = source_repository()
    selected = resolve_source_remote(remote)
    repo = selected["source_repo"]
    try:
        github("/branches/" + quote(branch, safe=""), proxy, repo=repo)
    except requests.HTTPError as error:
        if error.response is not None and error.response.status_code == 404:
            raise ValueError("所选远端分支不存在，请刷新分支列表") from error
        raise
    try:
        target = source_commit_info(
            github("/commits/" + quote(reference, safe=""), proxy, repo=repo), repo
        )
    except requests.HTTPError as error:
        if error.response is not None and error.response.status_code in (404, 422):
            raise ValueError("未找到该分支、提交 SHA 或 tag，请检查输入") from error
        raise
    try:
        protocol = github(
            "/contents/arknights_mower/utils/update_runtime.py?ref=" + target["sha"],
            proxy,
            repo=repo,
        )
        if protocol.get("type") != "file":
            raise ValueError("目标版本未包含可用的实例恢复模块")
    except requests.HTTPError as error:
        if error.response is not None and error.response.status_code == 404:
            raise ValueError(
                "该版本早于软件更新与实例恢复功能，无法从页面自动切换，请使用 Git 手动部署"
            ) from error
        raise
    plan = {
        "deployment": "source",
        "operation": "source-version",
        **selected,
        "channel": "dev",
        "source_branch": branch,
        "ref": target["sha"],  # Pin the resolved commit, even if the branch/tag moves.
        "commit": target["sha"],
        "version": "commit@" + target["sha"][:7],
        "notes": target["message"],
        "url": target["url"],
        "created_at": time.time(),
        "available": True,
        "force_available": True,
    }
    check_id = remember_check(plan)
    return {
        "ok": True,
        "check_id": check_id,
        "current_commit": current,
        **target,
        **selected,
        "version": plan["version"],
    }


def source_pulls(remote=None):
    _, _, proxy = source_repository()
    selected = resolve_source_remote(remote)
    pulls = []
    for page in range(1, 4):
        rows = github(
            f"/pulls?state=open&per_page=100&page={page}",
            proxy,
            repo=selected["source_repo"],
        )
        pulls.extend(
            {"number": row["number"], "title": row["title"]}
            for row in rows
            if not row.get("draft")
        )
        if len(rows) < 100:
            break
    return {"ok": True, "pulls": pulls, **selected}


def mergeable_source_pull(number, repo, proxy):
    if type(number) is not int or number <= 0:
        raise ValueError("请选择有效的 PR 编号")
    for attempt in range(3):
        pull = github(f"/pulls/{number}", proxy, repo=repo)
        if pull.get("state") != "open" or pull.get("draft"):
            raise ValueError(f"PR #{number} 已关闭、已合并或仍为草稿，无法选择更新")
        if pull.get("mergeable") is not None:
            break
        if attempt < 2:
            time.sleep(0.5 * (attempt + 1))
    if pull.get("mergeable") is False:
        raise ValueError(f"PR #{number} 存在合并冲突，暂不能用于更新")
    if pull.get("mergeable") is not True:
        raise ValueError(f"GitHub 正在计算 PR #{number} 的合并状态，请稍后重新检查")
    return pull


def source_pull_target(pull, repo):
    base = pull["base"]
    return (
        (base.get("repo") or {}).get("full_name", repo).casefold(),
        normalize_source_ref(base["ref"]),
    )


def source_branch_head(branch, repo, proxy):
    result = github("/branches/" + quote(branch, safe=""), proxy, repo=repo)
    return source_commit_info(result["commit"], repo)["sha"]


def source_pull_revision(number, repo, proxy):
    """Pin the branch and PR head; GitHub's generated merge may be stale."""
    pull = mergeable_source_pull(number, repo, proxy)
    target_repo, branch = source_pull_target(pull, repo)
    if target_repo != repo.casefold():
        raise ValueError("PR 的目标仓库已改变，请重新选择")
    # base.sha in a PR response may lag behind its actual target branch.
    base = source_branch_head(branch, repo, proxy)
    head = source_commit_info(pull["head"], repo)["sha"]
    return {
        "source_pr": number,
        "source_branch": branch,
        "base_commit": base,
        "head_commit": head,
        "ref": f"refs/pull/{number}/head",
        "commit": head,  # Replaced by the local merge SHA during preparation.
        "notes": f"#{number} {pull['title']}",
        "url": f"https://github.com/{repo}/commit/{head}",
        "author": (pull.get("user") or {}).get("login", ""),
        "date": pull.get("updated_at", ""),
    }


def check_source_pull(number, remote=None):
    if type(number) is not int or number <= 0:
        raise ValueError("请选择有效的 PR 编号")
    current, _, proxy = source_repository()
    selected = resolve_source_remote(remote)
    revision = source_pull_revision(number, selected["source_repo"], proxy)
    # Only the worker's actual merge can determine whether the resulting tree
    # contains the recovery module. The PR head alone may predate that module.
    plan = {
        "deployment": "source",
        "operation": "source-pr",
        **selected,
        **revision,
        "channel": "dev",
        "created_at": time.time(),
        "available": True,
        "force_available": True,
        "version": "PR@" + revision["head_commit"][:7],
    }
    return {
        "ok": True,
        "check_id": remember_check(plan),
        "current_commit": current,
        **selected,
        **revision,
        "sha": revision["head_commit"],
        "version": plan["version"],
        "message": revision["notes"],
    }


def check_source_pulls(numbers, remote=None):
    # Accept a single selection from an older page, never silently discard PRs.
    if not isinstance(numbers, list) or len(numbers) != 1:
        raise ValueError("仅支持选择一个 PR，请刷新页面后重新选择")
    return check_source_pull(numbers[0], remote)


def choose_release(releases, channel):
    candidates = []
    for release in releases:
        if (
            release.get("draft")
            or bool(release.get("prerelease")) != (channel == "beta")
            or not VERSION_RE.fullmatch(release.get("tag_name", ""))
            or is_nightly(release.get("tag_name", ""))
        ):
            continue
        try:
            published = datetime.fromisoformat(release.get("published_at"))
        except (TypeError, ValueError):
            continue
        if published.tzinfo is None:
            continue
        candidates.append((published, version_key(release["tag_name"]), release))
    if not candidates:
        raise ValueError("所选渠道暂无带有效发布时间的已发布版本")
    return max(candidates, key=lambda item: item[:2])[2]


def list_releases(proxy):
    releases = []
    page = 1
    while True:
        batch = github(f"/releases?per_page=100&page={page}", proxy)
        if not isinstance(batch, list):
            raise ValueError("GitHub Release 列表格式错误")
        releases.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    return releases


def release_index(channel):
    """Read the full and OTA assets for a channel in one MowerRelease request."""
    if channel not in ("stable", "beta", "dev"):
        raise ValueError("未知 Release 更新渠道")
    url = f"{OTA_INDEX_URL}/{channel}.json"
    try:
        response, _ = github_download.request_download(
            requests,
            "get",
            url,
            timeout=(10, 30),
            headers={"User-Agent": "Mower-Software-Update"},
        )
        with response:
            data = response.json()
    except (requests.RequestException, ValueError) as error:
        raise ValueError("MowerRelease 版本索引暂时不可用，请稍后重试") from error
    if (
        not isinstance(data, dict)
        or data.get("schema") != 1
        or not isinstance(data.get("version"), str)
        or not VERSION_RE.fullmatch(data["version"])
        or (
            "dev"
            if is_nightly(data["version"])
            else "beta"
            if "-" in data["version"]
            else "stable"
        )
        != channel
        or not isinstance(data.get("full_assets"), list)
        or not isinstance(data.get("ota_assets"), list)
        or not isinstance(data.get("history"), list)
        or any(
            not isinstance(asset, dict)
            for asset in data["full_assets"] + data["ota_assets"]
        )
    ):
        raise ValueError("MowerRelease 版本索引格式错误")
    return data


def latest_release_index(channel):
    """Admit newer, installable releases from more stable channels."""
    selected = release_index(channel)
    for promoted in {"dev": ("beta", "stable"), "beta": ("stable",)}.get(channel, ()):
        try:
            candidate = release_index(promoted)
            if version_key(candidate["version"]) <= version_key(selected["version"]):
                continue
            choose_asset(candidate, repo=OTA_REPO)
        except ValueError:
            # Optional channels may have no published package or index yet.
            continue
        selected = candidate
    return selected


def release_rollback_candidates(channel, proxy):
    """Return up to three published, compatible releases preceding this build."""
    if channel not in ("stable", "beta", "dev"):
        raise ValueError("未知 Release 更新渠道")
    try:
        index = release_index(channel)
    except ValueError:
        if channel == "stable":
            return []
        raise
    releases = [index, *index["history"]]
    current = __version__.split("+", 1)[0].removeprefix("v")
    current_release = next(
        (
            item
            for item in releases
            if isinstance(item, dict)
            and isinstance(item.get("version"), str)
            and item["version"].removeprefix("v") == current
        ),
        None,
    )
    if current_release is None:
        return []
    try:
        cutoff = datetime.fromisoformat(current_release["published_at"])
        if cutoff.tzinfo is None:
            return []
    except (KeyError, TypeError, ValueError):
        return []
    candidates = []
    for item in releases:
        if (
            item.get("draft")
            or not isinstance(item.get("version"), str)
            or not VERSION_RE.fullmatch(item["version"])
        ):
            continue
        try:
            published = datetime.fromisoformat(item["published_at"])
            if published.tzinfo is None or published >= cutoff:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        candidates.append((published, item))
    candidates.sort(key=lambda entry: entry[0], reverse=True)
    compatible = []
    for published, item in candidates[:3]:
        try:
            compatible.append((published, item, choose_asset(item, repo=OTA_REPO)))
        except (KeyError, TypeError, ValueError):
            continue
    return compatible


def release_rollback_options(channel):
    if not runtime.frozen():
        raise ValueError("源码部署请使用源码版本管理")
    network_settings.apply_http_proxy()
    proxy = network_settings.get_effective_settings()["http_proxy"]
    return {
        "ok": True,
        "options": [
            {
                "version": release["version"],
                "published_at": release["published_at"],
            }
            for _, release, _ in release_rollback_candidates(channel, proxy)
        ],
    }


def check_release_rollback(channel, version):
    if not runtime.frozen():
        raise ValueError("源码部署请使用源码版本管理")
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        raise ValueError("请选择可回退的 Release 版本")
    network_settings.apply_http_proxy()
    proxy = network_settings.get_effective_settings()["http_proxy"]
    selected = next(
        (
            (release, asset)
            for _, release, asset in release_rollback_candidates(channel, proxy)
            if release["version"] == version
        ),
        None,
    )
    if selected is None:
        raise ValueError("目标版本不在最近三个可回退版本中，请刷新列表")
    release, asset = selected
    plan = {
        "deployment": "release",
        "channel": channel,
        "proxy": proxy,
        "created_at": time.time(),
        "version": version,
        "downgrade": True,
        "notes": release.get("notes") or "暂无更新说明",
        "url": release["source_release"],
        "asset": asset,
        "available": True,
    }
    return {
        "ok": True,
        "channel": channel,
        "check_id": remember_check(plan),
        "available": True,
        "downgrade": True,
        "version": version,
        "notes": plan["notes"],
        "url": plan["url"],
        "message": "已选择回退版本，请确认后安装",
    }


def choose_asset(release, *, repo=REPO):
    system, arch = platform_asset()
    version = (release.get("version") or release.get("tag_name")).lstrip("v")
    extension = {"windows": "zip", "linux": "tar.gz", "macos": "dmg"}[system]
    name = f"arknights-mower_{version}_{system}_{arch}.{extension}"
    assets = release.get("full_assets", release.get("assets", []))
    asset = next((a for a in assets if a.get("name") == name), None)
    if not asset:
        message = f"此 Release 没有适配当前平台的 {name}"
        if system == "macos":
            message += "；macOS 旧版 ZIP 请手动安装"
        raise ValueError(message)
    digest = asset.get("digest") or ""
    if not isinstance(digest, str) or not re.fullmatch(
        r"sha256:[a-fA-F0-9]{64}", digest
    ):
        raise ValueError("Release 缺少 SHA-256 校验值；请下载安装包后手动上传")
    url = asset.get("url") or asset.get("browser_download_url") or ""
    if not isinstance(url, str) or not url.startswith(
        f"https://github.com/{repo}/releases/download/"
    ):
        raise ValueError("Release 下载地址不属于官方仓库")
    if type(asset.get("size")) is not int or asset["size"] <= 0:
        raise ValueError("Release 安装包大小无效")
    return {
        "name": name,
        "url": url,
        "size": asset["size"],
        "sha256": digest[7:].lower(),
    }


def choose_ota_asset(target_version, current_version, proxy="", release=None):
    """Use a published direct OTA when available; full Release remains authoritative."""
    system, arch = platform_asset()
    if system not in ("windows", "linux"):
        return None
    source = current_version.split("+", 1)[0].removeprefix("v")
    target = target_version.removeprefix("v")
    if not VERSION_RE.fullmatch(source) or not VERSION_RE.fullmatch(target):
        return None
    base_name = f"arknights-mower-ota_{source}_to_{target}_{system}_{arch}"
    if release is None:
        try:
            release = github(
                "/releases/tags/" + quote(target_version, safe=""),
                proxy,
                repo=OTA_REPO,
            )
        except (requests.RequestException, ValueError):
            return None
    if (
        not isinstance(release, dict)
        or release.get("draft")
        or (release.get("version") or release.get("tag_name")) != target_version
    ):
        return None
    assets = release.get("ota_assets", release.get("assets", []))
    asset = next(
        (
            a
            for candidate in (base_name + "_v2.zip", base_name + ".zip")
            for a in assets
            if a.get("name") == candidate
        ),
        None,
    )
    if not asset:
        return None
    digest = asset.get("digest") or ""
    url = asset.get("url") or asset.get("browser_download_url") or ""
    if not re.fullmatch(r"sha256:[a-fA-F0-9]{64}", digest) or not url.startswith(
        f"https://github.com/{OTA_REPO}/releases/download/"
    ):
        return None
    if not isinstance(asset.get("size"), int) or asset["size"] <= 0:
        return None
    return {
        "name": asset["name"],
        "url": url,
        "size": asset["size"],
        "sha256": digest[7:].lower(),
        "platform": system,
        "arch": arch,
    }


def source_tool_path():
    paths = os.environ.get("PATH", os.defpath).split(os.pathsep)
    if sys.platform == "darwin":
        # Finder/desktop launches do not inherit the interactive shell's PATH.
        paths.extend(("/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin"))
    return os.pathsep.join(dict.fromkeys(path for path in paths if path))


def source_tools(root):
    if not (root / ".git").exists():
        raise ValueError(
            "自动源码更新需要 Git 检出目录；下载的 Source code 压缩包不支持 Git 更新"
        )
    python = sys.executable
    environment = Path(sys.prefix).resolve()
    previous = {}
    # 分批启动时可能使用临时虚拟环境，下次更新仍须维护原安装的解释器。
    if rolling := os.environ.get("MOWER_ROLLING_JOB"):
        previous = runtime.read_json(
            runtime.state_dir() / "jobs" / rolling / "job.json", {}
        )
        if previous.get("id") != rolling or previous.get("root") != str(root):
            raise ValueError("无法确认滚动更新的原始安装目录")
        python = previous["python"]
        environment = Path(previous["python_prefix"])
    base_python = (
        previous.get("base_python")
        or getattr(sys, "_base_executable", None)
        or sys.executable
    )
    # Rebuild a project-owned venv at its existing path, regardless of its name.
    # Other environments are updated through the running interpreter's pip.
    # Never require users to rename, move or recreate their Python environment.
    local_environment = (
        environment != root.resolve()
        and environment.is_relative_to(root.resolve())
        and (environment / "pyvenv.cfg").is_file()
        and not Path(base_python).resolve().is_relative_to(environment)
    )
    system_site_packages = False
    if local_environment:
        system_site_packages = any(
            re.fullmatch(r"include-system-site-packages\s*=\s*true", line.strip(), re.I)
            for line in (environment / "pyvenv.cfg")
            .read_text(encoding="utf-8")
            .splitlines()
        )
    tool_path = source_tool_path()
    git, npm, node = (
        shutil.which(name, path=tool_path) for name in ("git", "npm", "node")
    )
    if not git or not npm or not node:
        raise ValueError(
            "未找到 "
            + "、".join(
                name
                for name, found in (("Git", git), ("npm", npm), ("Node.js", node))
                if not found
            )
            + "，请安装对应工具并检查启动环境的 PATH"
        )
    pip_available = previous.get(
        "pip_available", importlib.util.find_spec("pip") is not None
    )
    uv = (
        shutil.which(
            "uv",
            path=os.pathsep.join(
                (
                    tool_path,
                    str(Path.home() / ".local/bin"),
                    str(Path.home() / ".cargo/bin"),
                )
            ),
        )
        if not pip_available
        else None
    )
    return {
        "git": git,
        "npm": npm,
        "tool_path": tool_path,
        "python": python,
        "python_prefix": str(environment),
        "base_python": base_python,
        "original_python": python,
        "in_place_environment": not local_environment or not pip_available,
        "pip_available": pip_available,
        "uv": uv,
        "system_site_packages": system_site_packages,
        "source_environment": str(environment)
        if environment != root.resolve() and environment.is_relative_to(root.resolve())
        else "",
        "venv_dir": str(environment.relative_to(root.resolve()).as_posix())
        if local_environment
        else "",
    }


def info():
    root = runtime.update_root()
    deployment = "release" if runtime.frozen() else "source"
    blockers = []
    source_changes = ""
    if deployment == "source":
        try:
            tools = source_tools(root)
            require_clean_source(
                tools["git"], root, environment=tools.get("source_environment")
            )
        except SourceChangesError as exc:
            source_changes = str(exc)
        except Exception as exc:
            blockers.append(str(exc))
    elif not os.access(root, os.W_OK) or (
        root.suffix == ".app" and not os.access(root.parent, os.W_OK)
    ):
        blockers.append(
            "安装位置不可写；请先将程序移至可写目录（macOS 请移出 DMG 后运行）"
        )
    try:
        registered = runtime.instances()
    except runtime.InstanceScanError as exc:
        registered = []
        blockers.append(str(exc))
    else:
        if not any(
            (r["pid"] == os.getpid() and r["kind"] == "instance")
            or (r["pid"] == os.getppid() and r["kind"] == "manager")
            for r in registered
        ):
            blockers.append(
                "请通过 Mower 桌面程序或多开管理器启动；直接运行 Flask 或容器请使用原部署工具更新"
            )
    settings = get_settings()
    remotes = source_remotes() if deployment == "source" else []
    return {
        "ok": True,
        "version": __version__,
        "source_remotes": remotes,
        "deployment": deployment,
        "platform": sys.platform,
        "root": str(root),
        "channels": CHANNELS,
        "settings": {
            **settings,
            "proxy": network_settings.get_effective_settings()["http_proxy"],
        },
        "last_check": runtime.read_json(runtime.state_dir() / "last-check.json", {}),
        "blockers": blockers + ([source_changes] if source_changes else []),
        "source_changes": source_changes,
        "force_supported": deployment == "source" and not blockers,
        "instances": [
            {"name": r["name"] or "默认实例", "running": r["running"]}
            for r in registered
            if r["kind"] == "instance"
        ],
        "releases_url": RELEASES_URL if deployment == "source" else OTA_RELEASES_URL,
        "manual_supported": deployment == "release",
        "manual_ota_supported": deployment == "release"
        and platform_asset() == ("windows", "x64"),
        "rollback_supported": deployment == "release",
    }


def check(channel, proxy=None):
    if channel not in {c["value"] for c in CHANNELS}:
        raise ValueError("未知更新渠道")
    if channel == "dev" and runtime.frozen() and platform_asset() != ("windows", "x64"):
        raise ValueError("安装版开发版目前仅提供 Windows x64")
    network_settings.apply_http_proxy()
    proxy = (
        validate_proxy(proxy)
        if proxy is not None
        else network_settings.get_effective_settings()["http_proxy"]
    )
    deployment = "release" if runtime.frozen() else "source"
    plan = {
        "deployment": deployment,
        "channel": channel,
        "proxy": proxy,
        "created_at": time.time(),
    }
    if channel == "dev" and deployment == "source":
        branch = normalize_source_ref(get_settings()["source_branch"])
        selected = resolve_source_remote()
        commit = github(
            "/commits/" + quote(branch, safe=""), proxy, repo=selected["source_repo"]
        )
        plan.update(
            **selected,
            source_branch=branch,
            ref=commit["sha"],
            commit=commit["sha"],
            version=branch + "@" + commit["sha"][:7],
            notes=commit["commit"]["message"],
            url=f"https://github.com/{selected['source_repo']}/commits/"
            + quote(branch, safe=""),
        )
    elif deployment == "release":
        release_repo = OTA_REPO
        try:
            release = latest_release_index(channel)
        except ValueError:
            if channel != "stable":
                raise
            # The current stable Latest release has no installable packages,
            # so its MowerRelease index may not exist yet.
            release = github("/releases/latest", proxy)
            release_repo = REPO
        release_version = release.get("version") or release["tag_name"]
        plan.update(
            version=release_version,
            notes=release.get("notes") or release.get("body") or "暂无更新说明",
            url=release.get("source_release") or release["html_url"],
        )
    else:
        if channel == "stable":
            # Respect GitHub's Latest selection instead of comparing legacy
            # calendar versions (2025.x) numerically with current versions (4.x).
            try:
                releases = [github("/releases/latest", proxy)]
            except requests.HTTPError as error:
                if error.response is not None and error.response.status_code == 404:
                    raise ValueError("正式版渠道暂无已发布的 Latest Release") from error
                raise
        else:
            # /latest omits prereleases. Read every page before comparing their
            # publication times; creation time and API order are not sufficient.
            releases = list_releases(proxy)
        release = choose_release(releases, channel)
        plan.update(
            version=release["tag_name"],
            notes=release.get("body") or "暂无更新说明",
            url=release["html_url"],
        )
        if deployment == "source":
            commit = github("/commits/" + quote(release["tag_name"], safe=""), proxy)
            plan.update(
                ref="refs/tags/" + release["tag_name"],
                commit=commit["sha"],
                source_url=f"https://github.com/{REPO}.git",
                source_repo=REPO,
            )
    if deployment == "source":
        current = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=runtime.update_root(),
            text=True,
            encoding="utf-8",
            timeout=10,
            **runtime.hidden_console_options(),
        ).strip()
        available = current != plan["commit"]
    else:
        # A maintainer may withdraw a broken release or move Latest backwards.
        # Follow the selected channel, but never reinstall the same version.
        available = plan["version"].removeprefix("v") != __version__.split("+", 1)[
            0
        ].removeprefix("v")
        if available:
            plan["asset"] = choose_asset(release, repo=release_repo)
            ota = choose_ota_asset(
                plan["version"],
                __version__,
                proxy,
                release=release if release_repo == OTA_REPO else None,
            )
            if ota and ota["size"] < plan["asset"]["size"]:
                plan["ota_asset"] = ota
                plan["current_version"] = __version__
    plan["available"] = available
    plan["force_available"] = deployment == "source" and (
        available or current == plan["commit"]
    )
    check_id = remember_check(plan)
    result = {
        "ok": True,
        "channel": channel,
        "checked_at": time.time(),
        "check_id": check_id if available or plan["force_available"] else "",
        "available": available,
        "downgrade": False,
        "version": plan["version"],
        "notes": plan["notes"],
        "url": plan["url"],
        "message": "发现可用更新" if available else "当前版本已与所选渠道一致",
    }
    if deployment == "source":
        result.update(
            {
                key: plan[key]
                for key in ("source_url", "source_repo", "source_branch")
                if key in plan
            }
        )
    runtime.write_json(
        runtime.state_dir() / "last-check.json",
        {key: value for key, value in result.items() if key != "check_id"},
    )
    return result


def require_downgrade_confirmation(plan, confirmed):
    if not isinstance(confirmed, bool):
        raise ValueError("回退确认必须是布尔值")
    if plan.get("downgrade") and not confirmed:
        raise ValueError("回退到旧版本需要二次确认，请确认回退后再安装")


def submit(
    check_id, background=False, *, force=False, confirm_downgrade=False, automatic=False
):
    plan = _checks.get(check_id)
    if not plan or time.time() - plan["created_at"] > 1800:
        raise ValueError("版本检查已过期，请重新检查更新")
    if not force and not plan.get("available", True):
        raise ValueError("当前没有可用更新")
    if force and not plan.get("force_available", True):
        raise ValueError("当前检查结果不支持强制更新")
    require_downgrade_confirmation(plan, confirm_downgrade)
    uploaded = Path(plan["_upload"]) if plan.get("_upload") else None
    if uploaded is None:
        return start_job(
            plan,
            background,
            force=force,
            confirm_downgrade=confirm_downgrade,
            automatic=automatic,
        )
    try:
        if not uploaded.is_file():
            raise ValueError("已检查的安装包已过期或已使用，请重新上传")
        return start_job(
            plan,
            background,
            uploaded=uploaded,
            force=force,
            confirm_downgrade=confirm_downgrade,
            automatic=automatic,
        )
    finally:
        if not uploaded.exists():
            discard_upload(check_id)


def start_job(
    plan,
    background=False,
    uploaded=None,
    *,
    force=False,
    confirm_downgrade=False,
    automatic=False,
):
    require_downgrade_confirmation(plan, confirm_downgrade)
    state = runtime.state_dir()
    with runtime.submission_lock(state), runtime.manager_maintenance_lock(state):
        if automatic and not runtime.automatic_update_idle(runtime.instances(state)):
            return {"ok": True, "deferred": True}
        return _start_job(plan, background, uploaded, force=force, automatic=automatic)


def _start_job(plan, background=False, uploaded=None, *, force=False, automatic=False):
    if not isinstance(force, bool):
        raise ValueError("强制更新选项必须是布尔值")
    if force and (plan["deployment"] != "source" or uploaded is not None):
        raise ValueError("强制更新仅支持源码部署")
    if plan.get("source_prs"):
        raise ValueError("已取消多 PR 合并，请刷新页面后重新选择一个 PR")
    if plan.get("source_pr"):
        network_settings.apply_http_proxy()
        revision = source_pull_revision(
            plan["source_pr"],
            plan["source_repo"],
            network_settings.get_effective_settings()["http_proxy"],
        )
        if any(
            revision[key] != plan.get(key)
            for key in ("source_branch", "base_commit", "head_commit", "commit", "ref")
        ):
            raise ValueError("PR 或目标分支已改变，请重新检查并确认更新")
    details = info()
    if details["blockers"] and not (force and details.get("force_supported", False)):
        raise ValueError("；".join(details["blockers"]))
    network_settings.apply_http_proxy()
    root = runtime.update_root()
    tools = source_tools(root) if plan["deployment"] == "source" else {}
    if tools:
        require_clean_source(
            tools["git"], root, force=force, environment=tools.get("source_environment")
        )
    previous_settings = get_settings()
    if automatic and not runtime.automatic_update_idle(runtime.instances()):
        return {"ok": True, "deferred": True}
    state = runtime.state_dir()
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = state / "active"
    if lock.exists():
        owner = runtime.read_json(lock / "owner.json", {})
        if not owner or runtime.process_alive(owner.get("pid")):
            raise ValueError("同一安装目录已有更新任务，请等待完成")
        shutil.rmtree(lock)
    try:
        lock.mkdir()
    except FileExistsError as exc:
        raise ValueError("其他实例正在提交更新任务") from exc
    job_id = uuid4().hex
    work = state / "jobs" / job_id
    settings_written = False
    try:
        runtime.write_json(lock / "owner.json", {"id": job_id, "pid": os.getpid()})
        work.mkdir(parents=True, mode=0o700)
        job = {
            **{key: value for key, value in plan.items() if key != "_upload"},
            **tools,
            "id": job_id,
            "root": str(root),
            "state_dir": str(state),
            "data_root": str(get_path("@app", space="").resolve()),
            "background": bool(background),
            "force": force,
            "automatic": automatic,
            "github_proxy": github_download.get_proxy(),
            "network_settings_path": str(network_settings.settings_path()),
            "proxy": network_settings.get_effective_settings()["http_proxy"],
        }
        if uploaded:
            shutil.move(str(uploaded), work / plan["asset"]["name"])
        job.pop("github_token", None)
        job_path = work / "job.json"
        runtime.write_json(job_path, job)
        settings = {
            **previous_settings,
            "channel": job["channel"],
            "background": job["background"],
        }
        if plan.get("operation") == "source-pr":
            settings["auto_update"] = False
            settings["channel"] = previous_settings["channel"]
        if plan.get("operation") == "source-version":
            settings.update(auto_update=False, source_branch=plan["source_branch"])
            if plan.get("source_url"):
                # Remember the confirmed URL, not a local alias that may be retargeted.
                settings["source_remote"] = plan["source_url"]
        runtime.write_json(settings_path(), settings)
        settings_written = True
        runtime.write_json(
            state / "status.json",
            {
                "id": job_id,
                "status": "running",
                "phase": "preparing",
                "version": plan["version"],
                "message": "正在启动独立更新程序",
                "cancellable": True,
                "log_path": str(work / "update.log"),
            },
        )
        if plan["deployment"] == "source":
            # Stage PySocks before moving the old venv. Only pip's subprocess
            # receives this bootstrap module through PYTHONPATH.
            if any(
                value.lower().startswith(("socks5://", "socks5h://"))
                for key, value in os.environ.items()
                if key.lower() in ("http_proxy", "https_proxy", "all_proxy")
            ):
                try:
                    import socks
                except ImportError as exc:
                    raise ValueError(
                        "SOCKS 代理需要 PySocks，请先更新 Python 依赖"
                    ) from exc
                shutil.copy2(socks.__file__, work / "socks.py")
            for name in (
                "software_update_worker.py",
                "software_update_progress.py",
                "update_runtime.py",
                "github_download.py",
            ):
                shutil.copy2(Path(__file__).with_name(name), work / name)
            command = [
                tools["base_python"],
                str(work / "software_update_worker.py"),
                str(job_path),
            ]
        else:
            # Copy only application-owned runtime paths, never portable user data.
            runner = work / "runner" / root.name
            if root.suffix == ".app":
                shutil.copytree(root, runner, symlinks=True)
            else:
                runner.mkdir(parents=True)
                shutil.copytree(root / "_internal", runner / "_internal", symlinks=True)
                shutil.copy2(sys.executable, runner / Path(sys.executable).name)
            executable = runner / Path(sys.executable).resolve().relative_to(
                runtime.installation_root()
            )
            command = [str(executable), "--software-update-worker", str(job_path)]
        with (work / "update.log").open("ab") as log:
            process = subprocess.Popen(
                command,
                cwd=work,
                env=runtime.launch_environment({}),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                **runtime.detached_options(),
            )
        runtime.write_json(lock / "owner.json", {"id": job_id, "pid": process.pid})
        return {"ok": True, "id": job_id, "message": "更新任务已启动"}
    except Exception:
        shutil.rmtree(lock, ignore_errors=True)
        if settings_written:
            runtime.write_json(settings_path(), previous_settings)
        runtime.write_json(
            state / "status.json",
            {
                "id": job_id,
                "status": "failed",
                "phase": "failed",
                "message": "独立更新程序未能启动，请检查安装目录权限和可用磁盘空间",
            },
        )
        raise


def status():
    from arknights_mower.utils.software_update_progress import read_status

    return read_status(runtime.state_dir())


def force_restart(job_id):
    """仅允许当前处于等待跑单阶段的手动更新跳过等待。"""
    state = runtime.state_dir()
    with runtime.submission_lock(state):
        owner = runtime.read_json(state / "active/owner.json", {})
        current = runtime.read_json(state / "status.json", {})
        if (
            not job_id
            or job_id != owner.get("id")
            or not runtime.active_job(state)
            or job_id != current.get("id")
            or current.get("status") != "running"
            or current.get("phase") != "waiting_orders"
            or (state / "active/installing.json").exists()
            or (state / "active/orders-expired.json").exists()
            or (state / "active/cancel.json").exists()
        ):
            raise ValueError("更新任务未在等待跑单，请刷新状态")
        runtime.write_json(state / "active/force-restart.json", {"id": job_id})
    return {"ok": True, "message": "已请求跳过跑单等待并重启更新"}


def cancel(job_id):
    from arknights_mower.utils.software_update_progress import cancel_update

    return cancel_update(runtime.state_dir(), job_id)


def manual_plan(package, proxy=""):
    from .software_update_package import inspect_ota_package, inspect_package

    if not runtime.frozen():
        raise ValueError("Release 安装包用于独立包部署；源码部署请使用 Git 更新")
    system, arch = platform_asset()
    ota = inspect_ota_package(package, __version__, system, arch)
    metadata = ota or inspect_package(package, system, arch)
    version = metadata["version"]
    downgrade = version_key(version) < version_key(__version__)
    if (
        is_nightly(version)
        and is_nightly(__version__)
        and version_key(version) == version_key(__version__)
        and version != __version__.split("+", 1)[0].removeprefix("v")
    ):
        # Offline packages provide no trusted publication time for two SHAs.
        downgrade = True
    plan = {
        "deployment": "release",
        "manual": True,
        "manual_kind": "ota" if ota else "full",
        "available": True,
        "downgrade": downgrade,
        "channel": "dev"
        if is_nightly(version)
        else "beta"
        if "-" in version
        else "stable",
        "proxy": validate_proxy(proxy),
        "version": "v" + version,
        "asset": {"name": "package." + metadata["format"]},
        "created_at": time.time(),
    }
    if ota:
        plan["current_version"] = __version__
        plan["ota_asset"] = {
            "name": plan["asset"]["name"],
            "platform": system,
            "arch": arch,
        }
    return plan


def inspect_upload(upload, proxy=""):
    if not runtime.frozen():
        raise ValueError("Release 安装包用于独立包部署；源码部署请使用 Git 更新")
    if not upload:
        raise ValueError("请选择 Release 安装包")
    uploads = runtime.state_dir() / "uploads"
    uploads.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Clean abandoned previews on the next upload. Active inspections have no
    # ready marker and are not removed while a slow upload is still in progress.
    for previous in uploads.iterdir():
        marker = previous / "ready"
        if marker.is_file() and time.time() - marker.stat().st_mtime > 1800:
            shutil.rmtree(previous, ignore_errors=True)
    directory = uploads / uuid4().hex
    directory.mkdir(mode=0o700)
    package = directory / "package"
    try:
        digest = hashlib.sha256()
        size = 0
        with package.open("wb") as stream:
            while chunk := upload.stream.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_PACKAGE_BYTES:
                    raise ValueError("安装包超过 2 GiB 限制")
                digest.update(chunk)
                stream.write(chunk)
        plan = manual_plan(package, proxy)
        canonical = package.with_name(plan["asset"]["name"])
        package.rename(canonical)
        plan.update(_upload=str(canonical))
        plan["asset"].update(size=size, sha256=digest.hexdigest())
        if plan.get("ota_asset"):
            plan["ota_asset"].update(size=size, sha256=digest.hexdigest())
        check_id = remember_check(plan)
        (directory / "ready").touch()
        return {
            "ok": True,
            "check_id": check_id,
            "version": plan["version"],
            "downgrade": plan["downgrade"],
            "manual": True,
            "package_kind": plan["manual_kind"],
            "message": "OTA 差异包起点和目标版本检查通过，请确认安装"
            if plan["manual_kind"] == "ota"
            else "安装包版本信息检查通过，请确认安装",
            "confirm_message": (
                f"将使用本地 OTA 差异包从 {__version__} 更新到 {plan['version']}。"
                "安装前会校验当前文件并重建完整程序；校验失败时保留当前安装。"
                + ("旧版可能无法兼容当前配置或恢复任务。" if plan["downgrade"] else "")
                + "确认后将重启同一安装目录下的所有运行实例。"
            )
            if plan["manual_kind"] == "ota"
            else None,
        }
    except Exception:
        shutil.rmtree(directory, ignore_errors=True)
        raise


def discard_upload(check_id):
    with runtime.submission_lock(runtime.state_dir()):
        plan = _checks.get(check_id)
        if plan and plan.get("_upload"):
            _checks.pop(check_id, None)
            shutil.rmtree(Path(plan["_upload"]).parent, ignore_errors=True)
    return {"ok": True}


def upload_package(upload, proxy="", background=False, *, confirm_downgrade=False):
    """Compatibility entry point; inspection always precedes installation."""
    result = inspect_upload(upload, proxy)
    try:
        return submit(
            result["check_id"], background, confirm_downgrade=confirm_downgrade
        )
    finally:
        discard_upload(result["check_id"])
