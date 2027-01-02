"""Open a Scheduling Plan in the local instance window."""

from base64 import b64encode
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

from arknights_mower.utils.log import logger


def expose_plan_file_dialog(window, backend, url):
    import webview

    origin = urlsplit(url)[:2]
    choosing = Lock()

    def local_page():
        return urlsplit(str(window.get_current_url() or ""))[:2] == origin

    def show():
        selection = window.create_file_dialog(
            webview.FileDialog.OPEN,
            allow_multiple=False,
            file_types=(
                "排班表 (*.json;*.jpg;*.jpeg;*.png;*.webp;*.zip)",
                "所有文件 (*.*)",
            ),
        )
        if isinstance(selection, str):
            return selection
        return selection[0] if selection else None

    def choose_plan_file():
        if not choosing.acquire(blocking=False):
            return None
        try:
            if not local_page():
                return None
            if backend == "winforms":
                from arknights_mower.utils.folder_dialog import run_windows_dialog

                selected = run_windows_dialog(window, show)
            else:
                selected = show()
            if not selected or not local_page():
                return None
            from arknights_mower.utils.config_backup import MAX_BACKUP_BYTES

            path = Path(selected)
            if not path.is_file():
                return {"error": "请选择排班文件"}
            with path.open("rb") as stream:
                data = stream.read(MAX_BACKUP_BYTES + 1)
            if len(data) > MAX_BACKUP_BYTES:
                return {"error": f"排班文件不能超过 {MAX_BACKUP_BYTES // 1024**2} MiB"}
            return {"name": path.name, "content": b64encode(data).decode("ascii")}
        except Exception:
            logger.exception("打开排班文件失败")
            return {"error": "打开排班文件失败，请检查文件是否可读取"}
        finally:
            choosing.release()

    window.expose(choose_plan_file)
