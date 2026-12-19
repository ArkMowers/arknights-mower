"""Track resource download and installation independently of HTTP requests."""

from contextlib import nullcontext
from threading import RLock, Thread
from uuid import uuid4

from arknights_mower.utils.log import logger


class ResourceUpdateJob:
    def __init__(self, *, install_guard=nullcontext):
        self.install_guard = install_guard
        self.lock = RLock()
        self.thread = None
        self.job = {
            "id": "",
            "status": "idle",
            "phase": "idle",
            "message": "",
            "progress": None,
            "current": 0,
            "total": 0,
        }

    def snapshot(self):
        with self.lock:
            return dict(self.job)

    def running(self):
        with self.lock:
            return bool(
                self.job["status"] == "running"
                or self.thread
                and self.thread.is_alive()
            )

    def report(self, **values):
        with self.lock:
            self.job.update(values)

    def start(self, after_install=None, *, package_path=None, expected_version=None):
        with self.lock:
            if self.running():
                raise ValueError("资源更新正在进行中")
            self.job = {
                "id": uuid4().hex,
                "status": "running",
                "phase": "reading" if package_path else "downloading",
                "message": "正在读取本地资源包"
                if package_path
                else "正在连接资源下载地址",
                "progress": None,
                "current": 0,
                "total": 0,
            }
            self.thread = Thread(
                target=self.run,
                args=(after_install, package_path, expected_version),
                daemon=True,
            )
            try:
                self.thread.start()
            except Exception as error:
                self.report(status="error", phase="failed", message=str(error))
                raise
            return dict(self.job)

    def _install(self, package_path, expected_version):
        from arknights_mower.utils.resource_pkg import (
            download_resource_pkg,
            install_resource_pkg,
            resource_ota_full_asset,
        )

        if package_path is not None:
            from arknights_mower.utils.resource_ota import MAX_BYTES

            if not package_path.is_file():
                raise ValueError("请选择本地资源包文件")
            with package_path.open("rb") as stream:
                data = stream.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("资源包超过 512 MiB 限制")
        else:
            data = download_resource_pkg(
                callback=self.report, expected_version=expected_version
            )
            if data is None:
                raise ValueError("资源包下载失败，请检查网络")

        installed = install_resource_pkg(
            data, callback=self.report, expected_version=expected_version
        )
        if (
            package_path is None
            and not installed
            and (full := resource_ota_full_asset(data))
        ):
            self.report(
                phase="downloading",
                message="资源 OTA 校验失败，改用完整资源包",
                progress=0,
                current=0,
                total=full["size"],
            )
            data = download_resource_pkg(
                callback=self.report,
                asset=full,
                prefer_ota=False,
                expected_version=expected_version,
            )
            installed = data is not None and install_resource_pkg(
                data, callback=self.report, expected_version=expected_version
            )
        if not installed:
            raise ValueError("资源包安装失败，已保留原版本")

    def run(self, after_install, package_path=None, expected_version=None):
        try:
            with self.install_guard():
                self._install(package_path, expected_version)
            self.report(
                status="success",
                phase="done",
                progress=100,
                message="资源包已安装，各实例在任务间歇加载，无需重启 Mower",
            )
        except Exception as error:
            self.report(status="error", phase="failed", message=str(error))
            return
        if after_install:
            try:
                after_install()
            except Exception:
                logger.exception("资源已安装，但刷新窗口标题失败")
