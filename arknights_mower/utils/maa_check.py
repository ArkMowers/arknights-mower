import json
import logging
import os
import pathlib
import sys
from contextlib import ExitStack
from typing import TYPE_CHECKING

from arknights_mower.utils import config
from arknights_mower.utils.path import resolve_config_path
from arknights_mower.utils.update_runtime import frozen

if TYPE_CHECKING:
    from arknights_mower.utils.device.device import Device

MAA_CHECK_TIMEOUT = 30

MAA_CHECK_SCRIPT = r"""
import json
import sys

params = json.loads(sys.argv[1])
try:
    if params.get("version_only"):
        import ctypes
        library = ctypes.CDLL(params["core_path"])
        get_version = library.AsstGetVersion
        get_version.argtypes = []
        get_version.restype = ctypes.c_char_p
        version = get_version()
        print(json.dumps({"status": "success", "message": version.decode("utf-8") if version else ""}))
        raise SystemExit
    from arknights_mower.utils.maa_check import run_maa_check
    result = run_maa_check(params)
except Exception as e:
    result = {"status": "error", "message": "MAA测试异常：" + str(e)}

print(json.dumps(result, ensure_ascii=True))
"""


def maa_check_params(adb: str | None = None, *, device: "Device | None" = None) -> dict:
    """Reuse the active session's transport when the caller supplies its device."""
    from arknights_mower.utils.maa_bridge import CONNECTION, selected_profile
    from arknights_mower.utils.maa_storage import load_options

    target = resolve_config_path(str(config.conf.maa_path))
    params = {
        "maa_path": target,
        "load_options": {
            key: str(value) for key, value in load_options(target).items()
        },
        "maa_adb_path": (
            getattr(device.client, "adb_bin", None) if device is not None else None
        )
        or resolve_config_path(str(config.conf.maa_adb_path)),
        "adb": str(
            device.client.device_id
            if device is not None
            else config.conf.adb
            if adb is None
            else adb
        ),
        "maa_conn_preset": str(config.conf.maa_conn_preset),
        "maa_touch_option": str(config.conf.maa_touch_option),
    }
    saved = getattr(config.conf, "device", None)
    if (
        device is None
        and adb is None
        and getattr(saved, "preset_id", None) == "macos.mumu_pro"
    ):
        # Recheck the binding in the worker, outside the configuration lock.
        params["mumu_pro"] = saved.model_dump(mode="json")
    if (profile := selected_profile(config.conf, device)) is not None:
        params.update(
            bridge_profile=profile.model_dump(mode="json"),
            maa_adb_path=CONNECTION[0],
            adb=CONNECTION[1],
            maa_conn_preset=CONNECTION[2],
            maa_touch_option="adb",
        )
        if profile.mumu_app_index is None:
            serial = (
                device.client.device_id
                if device is not None
                else adb or profile.last_serial
            )
            if not serial and "mumu_pro" not in params:
                raise RuntimeError("请先在设备设置中测试并保存连接。")
            params["bridge_serial"] = serial
            params["bridge_adb"] = device.client.adb_bin if device is not None else ""
            if profile.screenshot_backend == "droidcast":
                params["bridge_rotate"] = config.conf.droidcast.rotate
    return params


def _mumu_pro_connection(params):
    from arknights_mower.utils.config.device_profile import DeviceProfile
    from arknights_mower.utils.device.mumu_pro import MuMuProController
    from arknights_mower.utils.device.preflight import PreflightService
    from arknights_mower.utils.device.preflight_io import ProductionPreflightIO

    profile = DeviceProfile.model_validate(params["mumu_pro"])
    serial = profile.last_serial
    if profile.topology_fingerprint:
        instance = MuMuProController().inspect(profile, timeout=6)
        if instance.state not in {"running", "starting"} or not instance.serial:
            raise RuntimeError(
                "请先启动所选 MuMu Pro 实例，等待 ADB 可用后再测试连接。"
            )
        serial = instance.serial
    if not serial.strip():
        raise RuntimeError("请先在设备设置中测试并保存连接。")
    adb = PreflightService(ProductionPreflightIO()).resolve_adb(profile)
    if "bridge_profile" in params:
        return dict(params, bridge_serial=serial, bridge_adb=adb)
    return dict(params, adb=serial, maa_adb_path=adb)


def _check_bridge(params):
    from types import SimpleNamespace

    from arknights_mower.utils.config.device_profile import DeviceProfile
    from arknights_mower.utils.maa_bridge import MowerBridge

    profile = DeviceProfile.model_validate(params["bridge_profile"])
    if profile.mumu_app_index is not None:
        return MowerBridge(profile)

    from arknights_mower.utils.device.preflight import PreflightService
    from arknights_mower.utils.device.preflight_io import ProductionPreflightIO

    settings = SimpleNamespace(
        droidcast=SimpleNamespace(rotate=params.get("bridge_rotate", False)),
        custom_screenshot=SimpleNamespace(
            command=os.environ.pop("MOWER_MAA_PREVIEW_COMMAND", "")
        ),
    )
    io = ProductionPreflightIO(lambda: settings)
    adb = params["bridge_adb"] or PreflightService(io).resolve_adb(profile)
    return MowerBridge(
        profile, preview=lambda: io.capture_frame(adb, params["bridge_serial"], profile)
    )


def run_maa_check(params: dict) -> dict[str, str]:
    """Run the MAA connectivity check against ``params`` and return the result.

    Both the source script and the frozen launcher call this in a disposable worker.
    """
    resources = ExitStack()
    try:
        python_dir = None
        if params.get("version_only"):
            from arknights_mower.utils.maa_update import read_installed_version

            return {
                "status": "success",
                "message": read_installed_version(params["maa_path"]),
            }
        maa_path = pathlib.Path(params["maa_path"])
        python_dir = str(maa_path / "Python")
        sys.path.insert(0, python_dir)

        try:
            from asst.asst import Asst
        except ModuleNotFoundError as exc:
            if exc.name not in {"asst", "asst.asst"}:
                raise
            raise RuntimeError(
                f"未找到 MAA 的 Python 接口 {maa_path / 'Python/asst/asst.py'}。"
                "请在更新设置中安装完整的 MAA，或选择包含 Python 和 resource 的目录。"
            ) from exc

        from arknights_mower.utils.maa_callback import MaaCallbackLog, parse_details

        reporter = MaaCallbackLog()
        failure = ""

        def callback(msg, details, arg):
            nonlocal failure
            if msg != 2:
                return
            data = parse_details(details)
            line = reporter.describe(msg, data)
            if line and line.level >= logging.ERROR:
                why = data.get("why")
                failure = line.text
                if isinstance(why, str) and why.strip():
                    failure += f"（{why.strip()[:256]}）"

        callback_func = Asst.CallBackType(callback)
        from arknights_mower.utils.maa_storage import load_options

        options = params.get("load_options") or load_options(maa_path)

        def with_log(message):
            if options.get("user_dir"):
                log = pathlib.Path(options["user_dir"]) / "debug/asst.log"
                if log.is_file():
                    return f"{message} MAA 日志：{log}"
            return message

        if not Asst.load(**options):
            from arknights_mower.utils.maa_runtime import resource_load_error

            raise RuntimeError(with_log(str(resource_load_error(maa_path))))
        if "mumu_pro" in params:
            params = _mumu_pro_connection(params)
        bridge = None
        if "bridge_profile" in params:
            from arknights_mower.utils.maa_bridge import load_preset

            load_preset(Asst, options)
            bridge = _check_bridge(params)
            resources.callback(bridge.close)
            os.environ["MOWER_MAA_BRIDGE"] = bridge.endpoint
            resources.callback(os.environ.pop, "MOWER_MAA_BRIDGE", None)
        asst = Asst(callback=callback_func)
        version = asst.get_version()
        touch_set = asst.set_instance_option(2, params["maa_touch_option"])
        if bridge and not touch_set:
            raise RuntimeError("MAA 无法使用 MowerBridge 触控模式。")
        # Match the desktop task's ADB transport and shared-server policy.
        asst.set_instance_option(4, "0")  # Disable AdbLite.
        asst.set_instance_option(5, "0")  # Leave the shared ADB server running.
        adb_path = params["maa_adb_path"]
        if not bridge:
            from arknights_mower.utils.device.adb_client.server import guard_adb
            from arknights_mower.utils.maa_runtime import maa_adb_command

            if not params["adb"].strip():
                raise RuntimeError("请先在设备设置中测试并保存连接。")
            guard_adb(adb_path, timeout=10)
            adb_path = maa_adb_command(adb_path)
        connected = asst.connect(adb_path, params["adb"], params["maa_conn_preset"])
        if bridge and (bridge.error or not bridge.has_frame):
            raise RuntimeError(
                bridge.error or "未获取设备画面，请检查 Mower 截图设置。"
            )
        if connected:
            return {"status": "success", "message": f"MAA {version} 连接成功"}
        message = failure or "MAA 连接失败，请检查设备连接和 MAA 连接配置。"
        return {"status": "connection_failed", "message": with_log(message)}
    except Exception as e:
        return {"status": "error", "message": "MAA测试异常：" + str(e)}
    finally:
        resources.close()
        # Only needed while loading `asst`; drop it so a process that re-runs the
        # check (or the test runner) does not leak the MAA dir onto sys.path.
        # Guard against python_dir being unset (e.g. params["maa_path"] missing)
        # so a NameError here never masks the real exception above.
        if python_dir is not None:
            try:
                sys.path.remove(python_dir)
            except ValueError:
                pass


def worker_main(payload_json: str) -> None:
    """Entry point for ``webview_ui.py --maa-check-worker``.

    The frozen launcher is the only runnable (``sys.executable`` is ``mower.exe``,
    not a Python interpreter), so a check executed with ``-c`` would spawn a whole
    second desktop window. Routing it here runs in a sub-process that exits before
    opening any window, while still giving the parent a process to time out.
    """
    result = run_maa_check(json.loads(payload_json))
    # ensure_ascii keeps the payload pure-ASCII so it survives a windowed frozen
    # launcher whose console encoding varies with the host locale (e.g. GBK/Win).
    text = json.dumps(result, ensure_ascii=True)
    if sys.stdout is None:
        # Windowed frozen exe may leave sys.stdout unset, but the inherited fd 1
        # (server's pipe) stays valid — write there instead of dropping the result.
        os.write(1, (text + "\n").encode("utf-8"))
    else:
        print(text, flush=True)


def maa_check_command(params: dict[str, str] | None = None) -> list[str]:
    payload = json.dumps(params or maa_check_params(), ensure_ascii=False)
    if frozen():
        # sys.executable is the mower launcher, so "-c <script>" would launch a
        # whole second Mower window (with "-c" read as the config space). Route the
        # check through the launcher's --maa-check-worker sub-command instead.
        executable = pathlib.Path(sys.executable)
        if executable.stem.casefold() in {"manager", "多开管理器"}:
            # The manager also probes MaaCore versions during maintenance.
            executable = executable.with_name("mower" + executable.suffix)
        return [str(executable), "--maa-check-worker", payload]
    return [sys.executable, "-c", MAA_CHECK_SCRIPT, payload]


def parse_maa_check_output(
    stdout: str, stderr: str = "", returncode: int | None = None
) -> dict[str, str]:
    for line in reversed(stdout.splitlines()):
        try:
            result = json.loads(line)
            return {
                "status": result.get("status", "error"),
                "message": result.get("message", ""),
            }
        except json.JSONDecodeError:
            pass

    message = "MAA测试进程异常退出"
    if returncode is not None:
        message += f"：{returncode}"
    if stderr.strip():
        message += f"，{stderr.strip().splitlines()[-1]}"
    return {"status": "error", "message": message}


def maa_check_timeout_result(timeout: int = MAA_CHECK_TIMEOUT) -> dict[str, str]:
    return {
        "status": "timeout",
        "message": f"MAA连通性测试超时（{timeout}秒），已终止测试进程",
    }
