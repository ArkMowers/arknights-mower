"""Offline coverage for local-only Windows MuMu controls."""

import json
import os
import subprocess
import sys
from unittest.mock import Mock

import pytest

from arknights_mower.utils.device import mumu_ads as ads
from arknights_mower.utils.device import mumu_channel as channel
from arknights_mower.utils.device import mumu_hosts as hosts
from arknights_mower.utils.device import mumu_updates as updates
from arknights_mower.utils.device import mumu_windows as windows
from arknights_mower.utils.device.mumu_discovery import MuMuDiscoveryIO
from arknights_mower.utils.device.mumu_windows import run_elevated as real_elevation
from arknights_mower.utils.mower_relay.protocol import allowed_request


@pytest.fixture
def installation(tmp_path, monkeypatch):
    folder = tmp_path / "模拟器" / "MuMuPlayer"
    main = folder / "configs" / "main"
    main.mkdir(parents=True)
    (folder / "nx_main").mkdir()
    (folder / "nx_main/MuMuManager.exe").touch()
    data = (
        b'\xef\xbb\xbf{\r\n "product":{"name":"MuMuPlayer","version":"6.8.21.0",'
        b'"install_dir":'
        + json.dumps(str(folder)).encode()
        + b',"channel":"keep","fchannel": "gw-win"}, "other":42\r\n}\r\n'
    )
    config = main / "install_config.json"
    config.write_bytes(data)
    (main.parent / config.name).write_bytes(data)
    entry = {
        "InstallLocation": str(folder),
        "UninstallString": f'"{folder / "uninstall.exe"}" /remove',
    }
    monkeypatch.setattr(
        MuMuDiscoveryIO, "_iterate_registry_keys", Mock(return_value=[entry])
    )
    return config


@pytest.fixture
def files(tmp_path, monkeypatch, installation):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(windows, "system_directory", lambda: tmp_path)
    monkeypatch.setattr(windows, "run_elevated", Mock(side_effect=AssertionError))
    monkeypatch.setattr(updates, "inspect", Mock(return_value={"state": "available"}))
    monkeypatch.setattr(hosts, "_run_elevated", Mock(side_effect=AssertionError))
    profile = tmp_path / "Netease" / "MuMuPlayer"
    image = profile / "data" / "startupImage"
    image.mkdir(parents=True)
    (image / "original").write_bytes(b"original")
    (profile / "install_config.json").write_bytes(installation.read_bytes())
    path = tmp_path / "drivers/etc/hosts"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"# test")
    return image, path


@pytest.mark.parametrize("legacy", [False, True])
def test_cache_round_trip_and_repeat(files, legacy):
    image, path = files
    if legacy:
        profile = image.parents[1].rename(image.parents[2] / "MuMuPlayer-12.0")
        image = (profile / "data/startupImage").rename(profile / "startupImage")
        (profile / "install_config.json").write_text('{"product":{"version":"4.0"}}')
    assert ads.operate("status")["startup"]["state"] == "available"
    assert image.is_dir()
    for _ in range(2):
        assert ads.operate("apply_startup")["startup"]["state"] == "applied"
        assert image.is_file()
    for _ in range(2):
        assert ads.operate("restore_startup")["startup"]["state"] == "available"
        assert (image / "original").read_bytes() == b"original"
    assert path.read_bytes() == b"# test"
    hosts._run_elevated.assert_not_called()


def test_foreign_placeholder_and_interrupted_restore(files):
    image, _ = files
    ads.operate("apply_startup")
    image.write_bytes(b"other")
    with pytest.raises(ads.AdSettingsError):
        ads.operate("restore_startup")
    assert image.read_bytes() == b"other"
    image.unlink()
    assert ads.operate("status")["startup"]["state"] == "interrupted"
    ads.operate("restore_startup")
    assert (image / "original").read_bytes() == b"original"


def test_restore_does_not_require_a_supported_version_for_reapplying(files):
    image, _ = files
    ads.operate("apply_startup")
    (image.parents[1] / "install_config.json").unlink()
    result = ads.operate("restore_startup")
    assert (image / "original").read_bytes() == b"original"
    assert not image.with_name("startupImage.mower-backup").exists()
    assert result["startup"]["state"] == "blocked"
    with pytest.raises(ads.AdSettingsError):
        ads.operate("apply_startup")


def test_invalid_startup_metadata_does_not_prevent_other_checks(files):
    image, _ = files
    (image.parents[1] / "install_config.json").write_bytes(b"[" * 3000 + b"]" * 3000)
    result = ads.operate("status")
    assert result["startup"]["state"] == "blocked"
    assert result["channel"]["state"] == "available"


def test_ambiguous_cache_is_untouched(files):
    image, _ = files
    second = image.parents[1] / image.name
    second.mkdir()
    with pytest.raises(ads.AdSettingsError):
        ads.operate("apply_startup")
    assert image.is_dir() and second.is_dir()


def test_interrupted_apply_rolls_back(files, monkeypatch):
    image, _ = files
    original = type(image).rename

    def fail_publish(path, target):
        if path.name == "placeholder":
            raise PermissionError()
        return original(path, target)

    monkeypatch.setattr(type(image), "rename", fail_publish)
    with pytest.raises(ads.AdSettingsError):
        ads.operate("apply_startup")
    assert (image / "original").read_bytes() == b"original"


@pytest.mark.parametrize(
    "action,target",
    [("apply_channel_arknights", b"yxmrfz2"), ("apply_channel_onmyoji", b"yx-yys")],
)
def test_channel_round_trip_preserves_other_changes(
    files, installation, action, target
):
    image, path = files
    config = installation
    record = config.with_name(channel._RECORD)
    other_configs = [image.parents[1] / config.name, config.parents[1] / config.name]
    before = config.read_bytes()
    assert ads.operate("status")["channel"] == {
        "state": "available",
        "current": "gw-win",
    }
    assert not record.exists()
    for _ in range(2):
        assert ads.operate(action)["channel"] == {
            "state": "applied",
            "current": target.decode(),
            "original": "gw-win",
        }
    assert json.loads(record.read_bytes()) == {
        "original": "gw-win",
        "target": target.decode(),
    }
    assert config.read_bytes() == before.replace(b"gw-win", target)
    for other in other_configs:
        assert other.read_bytes() == before
        assert not other.with_name(channel._RECORD).exists()
    config.write_bytes(config.read_bytes().replace(b"42", b"43"))
    for _ in range(2):
        assert ads.operate("restore_channel")["channel"]["current"] == "gw-win"
    assert config.read_bytes() == before.replace(b"42", b"43")
    assert not record.exists()
    assert path.read_bytes() == b"# test"
    hosts._run_elevated.assert_not_called()


def test_channel_does_not_claim_preexisting_value_or_override_another_writer(
    files, installation
):
    config = installation
    config.write_bytes(config.read_bytes().replace(b"gw-win", b"yxmrfz2"))
    with pytest.raises(ads.AdSettingsError, match="已经使用"):
        ads.operate("apply_channel_arknights")
    assert not (config.parent / channel._RECORD).exists()
    ads.operate("apply_channel_onmyoji")
    with pytest.raises(ads.AdSettingsError, match="先恢复"):
        ads.operate("apply_channel_arknights")
    changed = config.read_bytes().replace(b"yx-yys", b"other-release")
    config.write_bytes(changed)
    assert ads.operate("status")["channel"]["state"] == "blocked"
    with pytest.raises(ads.AdSettingsError, match="其他程序"):
        ads.operate("restore_channel")
    assert config.read_bytes() == changed


@pytest.mark.parametrize(
    "bad",
    [
        b'{"product":null}',
        b"not JSON",
        b"[]",
        b"unknown",
        b'{"product":{"name":"MuMuPlayer","version":"4.0","fchannel":"gw-win"}}',
        b'{"product":{"name":"MuMuPlayer","version":"6.0","fchannel":"gw","fchannel":"gw"}}',
        b'{"product":{"name":"MuMuPlayer","version":"6.0","fchannel":"../other"}}',
    ],
)
def test_invalid_channel_is_isolated(files, installation, bad):
    config = installation
    config.write_bytes(bad)
    status = ads.operate("status")
    assert status["channel"]["state"] == "blocked"
    assert status["telemetry"]["state"] == "available"
    with pytest.raises(ads.AdSettingsError):
        ads.operate("apply_channel_arknights")
    assert config.read_bytes() == bad


def test_interrupted_channel_write_is_recoverable(files, installation, monkeypatch):
    config = installation
    before = config.read_bytes()
    with monkeypatch.context() as scoped:
        scoped.setattr(type(config), "replace", Mock(side_effect=PermissionError))
        with pytest.raises(ads.AdSettingsError):
            ads.operate("apply_channel_arknights")
    assert ads.operate("status")["channel"]["state"] == "interrupted"
    assert ads.operate("restore_channel")["channel"]["state"] == "available"
    assert config.read_bytes() == before
    assert not (config.parent / channel._RECORD).exists()


def test_changed_channel_file_before_publication(files, installation, monkeypatch):
    config = installation
    before = config.read_bytes()
    rename = type(config).rename

    def concurrent_edit(path, target):
        result = rename(path, target)
        config.write_bytes(before.replace(b"42", b"123"))
        return result

    monkeypatch.setattr(type(config), "rename", concurrent_edit)
    with pytest.raises(ads.AdSettingsError, match="已变化"):
        ads.operate("apply_channel_arknights")
    ads.operate("restore_channel")
    assert config.read_bytes() == before.replace(b"42", b"123")


def test_channel_uses_uninstall_entry_without_a_user_profile(files, installation):
    image, _ = files
    (image.parents[1] / installation.name).unlink()
    entry = MuMuDiscoveryIO._iterate_registry_keys.return_value[0]
    del entry["InstallLocation"]
    status = ads.operate("apply_channel_arknights")
    assert status["channel"]["current"] == "yxmrfz2"
    assert json.loads(installation.read_bytes())["product"]["fchannel"] == "yxmrfz2"
    assert ads.operate("restore_channel")["channel"]["current"] == "gw-win"


@pytest.mark.parametrize(
    "problem", ["missing", "multiple", "manager", "config", "mismatch", "link"]
)
def test_unknown_installation_does_not_change_another_copy(
    files, installation, problem, monkeypatch
):
    image, _ = files
    folder = installation.parents[2]
    entries = MuMuDiscoveryIO._iterate_registry_keys.return_value
    if problem == "missing":
        entries.clear()
    elif problem == "multiple":
        entries.append({"InstallLocation": str(image.parents[1])})
    elif problem == "manager":
        (folder / "nx_main/MuMuManager.exe").unlink()
    elif problem == "config":
        installation.unlink()
    elif problem == "mismatch":
        product = json.loads(installation.read_bytes())["product"]
        product["install_dir"] = str(image.parents[1])
        installation.write_text(json.dumps({"product": product}))
    else:
        monkeypatch.setattr(
            type(folder), "is_junction", lambda p: p == folder / "configs"
        )
    copies = [
        image.parents[1] / installation.name,
        installation.parents[1] / installation.name,
        installation,
    ]
    before = {p: p.read_bytes() for p in copies if p.exists()}
    status = ads.operate("status")
    assert status["channel"]["state"] == "blocked"
    assert status["startup"]["state"] == "available"
    with pytest.raises(ads.AdSettingsError):
        ads.operate("apply_channel_arknights")
    assert {p: p.read_bytes() for p in copies if p.exists()} == before
    assert not any(p.with_name(channel._RECORD).exists() for p in copies)
    hosts._run_elevated.assert_not_called()


def test_channel_permission_denied_does_not_elevate_or_fall_back(
    files, installation, monkeypatch
):
    image, _ = files
    before = installation.read_bytes()
    monkeypatch.setattr(
        channel.tempfile, "TemporaryDirectory", Mock(side_effect=PermissionError)
    )
    with pytest.raises(ads.AdSettingsError, match="安装目录"):
        ads.operate("apply_channel_arknights")
    hosts._run_elevated.assert_not_called()
    assert installation.read_bytes() == before
    assert (image.parents[1] / installation.name).read_bytes() == before
    assert not installation.with_name(channel._RECORD).exists()


def test_channel_restore_preserves_emulator_update(files, installation):
    before = installation.read_bytes()
    ads.operate("apply_channel_arknights")
    updated = before.replace(b"6.8.21.0", b"6.8.22.0")
    installation.write_bytes(updated)
    assert ads.operate("status")["channel"]["state"] == "interrupted"
    assert ads.operate("restore_channel")["channel"]["state"] == "available"
    assert installation.read_bytes() == updated
    assert not installation.with_name(channel._RECORD).exists()


@pytest.mark.parametrize("domain", hosts.GROUPS["telemetry"])
def test_telemetry_conflict_does_not_block_messages(files, domain):
    _, path = files
    original = b"::1 alias " + domain.upper() + b". # user entry"
    path.write_bytes(original)
    status = ads.operate("status")
    assert status["telemetry"]["state"] == "blocked"
    assert status["messages"]["state"] == "available"
    for action in ("apply_telemetry", "restore_telemetry"):
        with pytest.raises(ads.AdSettingsError):
            ads.operate(action)
    hosts._run_elevated.assert_not_called()
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "existing",
    [
        b"::1 alias MUMU.NIE.NETEASE.COM. # keep",
        b"127.0.0.1 g.fp.ps.netease.com",
        b"# Mower MuMu messages\n",
        b"\x00bad encoding",
        hosts._block("messages") * 2,
    ],
)
def test_existing_hosts_conflict(files, existing):
    _, path = files
    path.write_bytes(existing)
    assert ads.operate("status")["messages"]["state"] == "blocked"
    for action in ("apply_messages", "restore_messages"):
        with pytest.raises(ads.AdSettingsError):
            ads.operate(action)
    assert path.read_bytes() == existing
    hosts._run_elevated.assert_not_called()


def test_cancel_or_unconfirmed_write(files):
    _, path = files
    hosts._run_elevated.side_effect = hosts.HostsError("已取消")
    with pytest.raises(ads.AdSettingsError, match="已取消"):
        ads.operate("apply_messages")
    hosts._run_elevated.side_effect = None
    with pytest.raises(ads.AdSettingsError, match="无法确认"):
        ads.operate("apply_messages")
    assert path.read_bytes() == b"# test"


def test_updater_rule_is_independent_and_rechecked(files, installation):
    image, path = files
    config = installation.read_bytes()
    assert ads.operate("status")["updates"]["state"] == "available"
    ads.operate("restore_updates")
    windows.run_elevated.assert_not_called()

    def change(script):
        assert script in (updates._APPLY, updates._RESTORE)
        updates.inspect.return_value = {
            "state": "applied" if script == updates._APPLY else "available"
        }
        return 0

    windows.run_elevated.side_effect = change
    for _ in range(2):
        assert ads.operate("apply_updates")["updates"]["state"] == "applied"
    windows.run_elevated.assert_called_once_with(updates._APPLY)
    assert ads.operate("restore_updates")["updates"]["state"] == "available"
    assert windows.run_elevated.call_args.args == (updates._RESTORE,)
    assert image.is_dir() and path.read_bytes() == b"# test"
    assert installation.read_bytes() == config
    hosts._run_elevated.assert_not_called()


def test_updater_conflict_cancellation_and_failed_readback(files):
    updates.inspect.return_value = {"state": "blocked", "reason": "规则冲突"}
    assert ads.operate("status")["messages"]["state"] == "available"
    for action in ("apply_updates", "restore_updates"):
        with pytest.raises(ads.AdSettingsError, match="冲突"):
            ads.operate(action)
    windows.run_elevated.assert_not_called()
    updates.inspect.return_value = {"state": "available"}
    windows.run_elevated.side_effect = windows.ElevationError("已取消")
    with pytest.raises(ads.AdSettingsError, match="已取消"):
        ads.operate("apply_updates")
    windows.run_elevated.side_effect = None
    windows.run_elevated.return_value = 0
    with pytest.raises(ads.AdSettingsError, match="未能确认"):
        ads.operate("apply_updates")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")
def test_updater_scripts_use_one_owned_outbound_rule(installation):
    root = installation.parents[2]
    (root / "nx_main/MuMuNxUpdater.exe").touch()
    # Replace every firewall cmdlet name before launching a non-elevated shell.
    fake = r"""
$programPath = [IO.Path]::Combine($env:TEST_ROOT, 'nx_main\MuMuNxUpdater.exe')
$fakeKey = [PSCustomObject]@{}
$fakeKey | Add-Member ScriptMethod OpenSubKey { return $this }
$fakeKey | Add-Member ScriptMethod GetValue { return $env:TEST_ROOT }
$fakePolicy = [PSCustomObject]@{ CurrentProfileTypes = 4; LocalPolicyModifyState = 0 }
$fakePolicy | Add-Member ScriptMethod FirewallEnabled { return $true }
$saved = [PSCustomObject]@{
    Name='Mower.MuMu.Updater'; DisplayName='Mower - MuMu updater'
    Description='Mower MuMu updater: ' + $programPath; PolicyStoreSourceType='Local'
    Action='Block'; Direction='Outbound'; Enabled='True'; Profile='Any'
    EnforcementStatus=@('ProfileInactive','Enforced')
}
$app = $programPath
switch ($env:CASE) {
    'absent' { $saved = $null }
    'other' { $app = [IO.Path]::Combine($env:TEST_ROOT, 'nx_main\MuMuManager.exe') }
    'inactive' { $saved.EnforcementStatus = 'Inactive' }
    'policy' { $saved = $null; $fakePolicy.LocalPolicyModifyState = 1 }
    'foreign' { $saved.Description = 'Someone else' }
}
function Get-FakeFirewallRule($PolicyStore, $Name) { return $script:saved }
function Get-FakeFirewallApplicationFilter { process { @{ Program=$app } } }
function Get-FakeFirewallServiceFilter {
    process { @{ Service = if ($env:CASE -eq 'service') { 'OtherService' } else { 'Any' } } }
}
function Get-FakeFirewallInterfaceFilter {
    process { @{ InterfaceAlias = if ($env:CASE -eq 'interface') { 'Ethernet' } else { 'Any' } } }
}
function Get-FakeFirewallInterfaceTypeFilter {
    process { @{ InterfaceType = if ($env:CASE -eq 'wireless') { 'Wireless' } else { 'Any' } } }
}
function Get-FakeFirewallAddressFilter { process { @{ LocalAddress='Any'; RemoteAddress='Any' } } }
function Get-FakeFirewallPortFilter { process { @{ Protocol='Any' } } }
function New-FakeFirewallRule($PolicyStore,$Name,$DisplayName,$Description,$Program,
                              $Direction,$Action,$Enabled,$Profile) {
    if ($saved -or $Program -ne $programPath -or $Direction -ne 'Outbound' -or
        $Action -ne 'Block' -or $Profile -ne 'Any' -or $Enabled -ne 'True' -or
        $PolicyStore -ne 'PersistentStore' -or $Name -ne 'Mower.MuMu.Updater' -or
        $Description -ne ('Mower MuMu updater: ' + $programPath)) { throw 'wrong rule' }
    'created'
}
function Remove-FakeFirewallRule {
    process {
        if ($_ -ne $script:saved) { throw 'wrong rule' }
        $script:saved = $null
        'removed'
    }
}
"""

    def run(script, case, code, output=b""):
        assert '"' not in script
        script = (
            script.replace("-NetFirewall", "-FakeFirewall")
            .replace(
                "[Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine', $view)",
                "$fakeKey",
            )
            .replace("New-Object -ComObject HNetCfg.FwPolicy2", "$fakePolicy")
        )
        result = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                fake + script,
            ],
            cwd=root,
            env=dict(os.environ, TEST_ROOT=str(root), CASE=case),
            capture_output=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=12,
        )
        assert result.returncode == code, result.stderr
        assert result.stdout.strip() == output

    run(updates._STATUS, "absent", 0)
    run(updates._APPLY, "absent", 0, b"created")
    run(updates._STATUS, "ours", 10)
    run(updates._STATUS, "inactive", 14)
    run(updates._APPLY, "policy", 15)
    run(updates._RESTORE, "other", 12)
    run(updates._RESTORE, "foreign", 12)
    for changed in ("service", "interface", "wireless"):
        run(updates._RESTORE, changed, 12)
    run(updates._APPLY, "foreign", 12)
    (root / "nx_main/MuMuNxUpdater.exe").unlink()
    run(updates._STATUS, "ours", 14)
    run(updates._RESTORE, "ours", 0, b"removed")
    run(updates._APPLY, "absent", 11)


@pytest.fixture
def local_edit(files, monkeypatch):
    _, path = files
    commands = []

    def run(script):
        # Substitute only the system directory. Never elevate or access system hosts.
        assert script.count("[Environment]::SystemDirectory") == 1
        assert '"' not in script
        script = script.replace("[Environment]::SystemDirectory", "$env:TEST_DIRECTORY")
        env = dict(os.environ, TEST_DIRECTORY=str(path.parents[2]))
        commands.append(script)
        return subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            env=env,
            timeout=12,
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ).returncode

    monkeypatch.setattr(hosts, "_run_elevated", run)
    return run, commands


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")
def test_real_edit_on_temporary_file_only(files, local_edit):
    image, path = files
    run, commands = local_edit
    before = b"\xef\xbb\xbf# comment\xff\n192.0.2.5 example.com"
    path.write_bytes(before)
    for _ in range(2):
        assert ads.operate("apply_messages")["messages"]["state"] == "applied"
    assert len(commands) == 1
    assert path.read_bytes() == before + hosts._block("messages")
    stale = hosts._script("messages", False, hosts.inspect(path, "messages")[1])
    extra = b"127.0.0.1 preserved\r\n"
    with path.open("ab") as file:
        file.write(extra)
    assert run(stale) == 2
    assert path.read_bytes() == before + hosts._block("messages") + extra
    assert ads.operate("restore_messages")["messages"]["state"] == "available"
    assert path.read_bytes() == before + b"\r\n" + extra
    assert image.is_dir()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")
@pytest.mark.parametrize("first", ["messages", "telemetry"])
@pytest.mark.parametrize("remove_first", ["messages", "telemetry"])
def test_independent_host_groups(files, local_edit, first, remove_first):
    _, path = files
    _, commands = local_edit
    original = path.read_bytes()
    other = {"messages": "telemetry", "telemetry": "messages"}
    for group in (first, other[first]):
        assert ads.operate("apply_" + group)[group]["state"] == "applied"
    for domain in (
        "report.mumu.nie.netease.com",
        "shence-api.mumu.163.com",
        "sentry.netease.com",
    ):
        assert path.read_bytes().count(b"127.0.0.1 " + domain.encode() + b"\r\n") == 1
    ads.operate("apply_telemetry")
    assert len(commands) == 2
    result = ads.operate("restore_" + remove_first)
    assert result[remove_first]["state"] == "available"
    assert result[other[remove_first]]["state"] == "applied"
    assert path.read_bytes() == original + hosts._block(other[remove_first])
    ads.operate("restore_" + other[remove_first])
    assert path.read_bytes() == original
    assert len(commands) == 4


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shell")
def test_uac_cancel_and_handle_cleanup(tmp_path, monkeypatch):
    import ctypes

    monkeypatch.setattr(windows, "system_directory", lambda: tmp_path)
    shell = Mock()
    monkeypatch.setattr(ctypes, "WinDLL", Mock(return_value=shell))
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 1223)
    shell.ShellExecuteExW.return_value = 0
    script = hosts._script("messages", True, "a" * 64)
    with pytest.raises(windows.ElevationError, match="已取消"):
        windows.run_elevated(script)

    def start(pointer):
        info = pointer._obj
        assert info.lpVerb == "runas" and info.lpFile.endswith("powershell.exe")
        assert info.lpParameters.endswith('"' + script + '"')
        info.hProcess = 123
        return 1

    shell.ShellExecuteExW.side_effect = start
    kernel = Mock()
    monkeypatch.setattr(ctypes.windll, "kernel32", kernel)
    kernel.WaitForSingleObject.return_value = 258
    kernel.GetProcessId.return_value = 123
    monkeypatch.setattr(windows.runtime, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(windows.runtime, "process_identity", lambda pid: {})
    with pytest.raises(windows.ElevationError, match="超时"):
        windows.run_elevated(script)
    assert kernel.CloseHandle.call_args.args[0].value == 123


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shell")
@pytest.mark.parametrize("pid", [0, 123])
def test_timeout_without_process_record_retains_handle(tmp_path, monkeypatch, pid):
    import ctypes

    shell, kernel = Mock(), Mock()
    monkeypatch.setattr(windows.runtime, "state_dir", lambda: tmp_path)
    monkeypatch.setattr(windows.runtime, "process_identity", lambda pid: {})
    monkeypatch.setattr(windows.runtime, "write_json", Mock(side_effect=OSError))
    monkeypatch.setattr(
        windows.runtime, "process_alive", lambda pid: pid == os.getpid()
    )
    monkeypatch.setattr(windows, "system_directory", lambda: tmp_path)
    monkeypatch.setattr(ctypes, "WinDLL", Mock(return_value=shell))
    monkeypatch.setattr(ctypes.windll, "kernel32", kernel)
    monkeypatch.setattr(windows, "Thread", Mock())
    shell.ShellExecuteExW.side_effect = lambda info: (
        setattr(info._obj, "hProcess", 321) or 1
    )
    kernel.GetProcessId.return_value = pid
    kernel.WaitForSingleObject.side_effect = [258, 258, 0]
    with pytest.raises(windows.ElevationError, match="超时"), windows.maintenance():
        windows.run_elevated("exit 0")
    kernel.CloseHandle.assert_not_called()
    assert windows.maintenance_active()
    with pytest.raises(windows.ElevationError, match="仍在执行"), windows.maintenance():
        pytest.fail("second write admitted")
    watcher = windows.Thread.call_args.kwargs
    watcher["target"](*watcher["args"])
    kernel.CloseHandle.assert_called_once()
    assert not windows.maintenance_active()


def test_operation_in_progress_rejects_second_write(files):
    _, path = files
    with ads._operation:
        assert ads.operate("status")["messages"]["state"] == "available"
        with pytest.raises(ads.AdSettingsError, match="另一项"):
            ads.operate("apply_messages")
    assert path.read_bytes() == b"# test"
    hosts._run_elevated.assert_not_called()


@pytest.fixture
def local_mumu(tmp_path, monkeypatch):
    import server
    from arknights_mower.utils import update_runtime as runtime

    monkeypatch.setattr(runtime, "state_dir", lambda: tmp_path / "runtime")
    monkeypatch.setenv("MOWER_MANAGED", "")
    monkeypatch.setattr(server.app, "token", "current", raising=False)
    monkeypatch.setattr(server, "mower_thread", None)
    monkeypatch.setattr(server, "active_job", lambda: False)
    headers = {"token": "current", "Origin": "http://localhost"}

    def request(action):
        return server.app.test_client().post(
            "/admin/mumu-ads", json={"action": action}, headers=headers
        )

    return request


@pytest.mark.skipif(sys.platform != "win32", reason="Windows settings")
def test_standalone_admission_during_consent(local_mumu, monkeypatch):
    import server
    from arknights_mower.utils import crash_recovery, instance_supervisor
    from arknights_mower.utils.config_profiles import current_generation

    client = server.app.test_client()
    headers = {"token": "current"}
    worker = Mock()
    monkeypatch.setattr(server, "Thread", worker)
    monkeypatch.setattr(server, "set_mower_thread", Mock())
    monkeypatch.setattr(server, "_collect_maa_check_result", Mock())
    monkeypatch.setattr(crash_recovery, "request_resume", Mock())
    monkeypatch.setattr(instance_supervisor, "task_intent", Mock())
    monkeypatch.setattr(server, "Timer", Mock())
    monkeypatch.setattr(server, "scheduled_start_timer", Mock())
    monkeypatch.setattr(server, "scheduled_start_at", 1000)
    monkeypatch.setattr(server, "scheduled_start_generation", current_generation())
    monkeypatch.setattr(server, "scheduled_start_type", "2")
    monkeypatch.setattr(server, "scheduled_start_order", None)
    monkeypatch.setattr(server, "scheduled_start_handoff", None)

    def change(action):
        assert client.get("/start/2", headers=headers).data == b"false"
        for path in (
            "/device/performance-test",
            "/device/start",
            "/device/discover",
            "/device/preflight",
        ):
            assert client.post(path, headers=headers, json={}).status_code == 409
        server._run_scheduled_start(server.scheduled_start_timer, current_generation())
        assert server.scheduled_start_timer is server.Timer.return_value
        assert server.scheduled_start_at == 1000
        worker.assert_not_called()
        raise ads.AdSettingsError("已取消管理员授权")

    monkeypatch.setattr(ads, "operate", change)
    response = local_mumu("apply_messages")
    assert response.status_code == 409 and "已取消" in response.json["message"]
    with monkeypatch.context() as context:
        start = Mock(return_value=True)
        context.setattr(server, "_start_mower", start)
        server._run_scheduled_start(server.scheduled_start_timer, current_generation())
        start.assert_called_once_with("2")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shell")
def test_pending_elevation_blocks_restore_until_exit(files, local_mumu, monkeypatch):
    import ctypes

    import server
    from arknights_mower.utils import update_runtime as runtime

    monkeypatch.setattr(windows, "run_elevated", real_elevation)
    shell, kernel = Mock(), Mock()
    monkeypatch.setattr(ctypes, "WinDLL", Mock(return_value=shell))
    monkeypatch.setattr(ctypes.windll, "kernel32", kernel)
    kernel.GetProcessId.return_value = 123
    kernel.WaitForSingleObject.return_value = 258
    monkeypatch.setattr(
        runtime, "process_identity", lambda pid: {"process_created_at": 99}
    )
    alive = Mock(return_value=True)
    monkeypatch.setattr(runtime, "registered_process_alive", alive)

    def start(pointer):
        pointer._obj.hProcess = 321
        return 1

    shell.ShellExecuteExW.side_effect = start
    first = local_mumu("apply_updates")
    assert first.status_code == 409 and "超时" in first.json["message"]
    assert local_mumu("status").status_code == 200
    assert local_mumu("restore_updates").status_code == 409
    assert local_mumu("apply_messages").status_code == 409
    monkeypatch.setattr(server, "Thread", Mock(side_effect=AssertionError))
    assert (
        server.app.test_client().get("/start/2", headers={"token": "current"}).data
        == b"false"
    )
    assert alive.call_args.args[0]["pid"] == 123
    assert alive.call_args.args[0]["process_created_at"] == 99
    shell.ShellExecuteExW.assert_called_once()
    kernel.CloseHandle.assert_called_once()
    alive.return_value = False
    updates.inspect.side_effect = [{"state": "applied"}, {"state": "available"}]
    kernel.WaitForSingleObject.return_value = 0
    assert local_mumu("restore_updates").status_code == 200
    assert shell.ShellExecuteExW.call_count == 2


@pytest.mark.skipif(sys.platform != "win32", reason="Windows settings")
def test_manager_change_during_device_configuration(local_mumu, monkeypatch):
    from contextlib import ExitStack

    import server
    from arknights_mower.__main__ import device_control

    client = server.app.test_client()
    start = Mock(side_effect=AssertionError)
    monkeypatch.setattr(device_control, "start_bound", start)
    conf = type(server.config.conf)
    original = conf.updated
    with ExitStack() as manager:

        def prepare(settings, changes):
            manager.enter_context(windows.maintenance())
            return original(settings, changes)

        monkeypatch.setattr(conf, "updated", prepare)
        reply = client.post("/device/start", headers={"token": "current"}, json={})
        assert reply.status_code == 409 and "MuMu" in reply.json["message"]
        start.assert_not_called()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows settings")
def test_device_start_excludes_manager_changes_until_return(local_mumu, monkeypatch):
    import server
    from arknights_mower.__main__ import device_control

    def launch(*args, **kwargs):
        with pytest.raises(windows.ElevationError, match="设备"), windows.maintenance():
            pytest.fail("manager admitted a write during launch")
        return Mock(to_dict=lambda: {"ok": True})

    monkeypatch.setattr(device_control, "start_bound", launch)
    reply = server.app.test_client().post(
        "/device/start", headers={"token": "current"}, json={}
    )
    assert reply.status_code == 200 and reply.json["ok"]
    monkeypatch.setattr(ads, "operate", Mock(return_value={"ok": True}))
    assert local_mumu("apply_updates").status_code == 200


def test_device_operations_can_overlap_and_release_on_error(tmp_path, monkeypatch):
    monkeypatch.setattr(windows.runtime, "state_dir", lambda: tmp_path)
    with windows.device_operation():
        with pytest.raises(RuntimeError, match="offline"), windows.device_operation():
            raise RuntimeError("offline")
        with pytest.raises(windows.ElevationError, match="设备"), windows.maintenance():
            pytest.fail("the first device operation is still active")
    with windows.maintenance():
        with (
            pytest.raises(windows.ElevationError, match="MuMu"),
            windows.device_operation(),
        ):
            pytest.fail("the write is still active")
    with windows.maintenance():
        assert windows.maintenance_active()


def test_managed_instance_rejects_mumu_checks_and_changes(monkeypatch):
    import server

    monkeypatch.setenv("MOWER_MANAGED", "1")
    monkeypatch.setattr(server.app, "token", "current", raising=False)
    monkeypatch.setattr(ads, "operate", Mock(side_effect=AssertionError))
    client = server.app.test_client()
    headers = {"token": "current", "Origin": "http://localhost"}
    for action in ads.ACTIONS:
        response = client.post(
            "/admin/mumu-ads", json={"action": action}, headers=headers
        )
        assert response.status_code == 403
    ads.operate.assert_not_called()


def test_route_requires_local_authenticated_request(monkeypatch, tmp_path):
    import server

    monkeypatch.setattr(windows.runtime, "state_dir", lambda: tmp_path)
    from arknights_mower.__main__ import device_control

    monkeypatch.setattr(server.app, "token", "current", raising=False)
    monkeypatch.setattr(ads, "operate", Mock(return_value={"ok": True}))
    client = server.app.test_client()
    url = "/admin/mumu-ads"
    valid = {"token": "current", "Origin": "http://localhost"}
    payload = {"action": "apply_messages"}
    assert not allowed_request("POST", url)
    for headers in (
        {},
        {"token": "bad"},
        {"token": "current"},
        dict(valid, Origin="https://invalid.example"),
    ):
        assert client.post(url, json=payload, headers=headers).status_code == 403
    for environ in (
        {"REMOTE_ADDR": "192.0.2.1"},
        {"mower.relay": True},
        {"HTTP_HOST": "bad.example"},
    ):
        assert (
            client.post(
                url, json=payload, headers=valid, environ_overrides=environ
            ).status_code
            == 403
        )
    assert client.get(url, headers=valid).status_code in (404, 405)
    ads.operate.assert_not_called()
    if sys.platform != "win32":
        assert client.post(url, json=payload, headers=valid).status_code == 400
        return
    for data in (
        {"action": "exec"},
        dict(payload, path="other"),
        {},
        None,
        {"action": "apply_channel_custom"},
        {"action": "apply_channel_arknights", "channel": "override"},
        {"action": "apply_telemetry", "domains": ["example.com"]},
        {"action": "apply_updates", "program": "other.exe"},
        {"action": "restore_updates", "name": "other"},
    ):
        assert client.post(url, json=data, headers=valid).status_code == 400
    monkeypatch.setattr(server, "mower_thread", Mock(is_alive=lambda: True))
    assert client.post(url, json=payload, headers=valid).status_code == 409
    ads.operate.assert_not_called()
    assert client.post(url, json={"action": "status"}, headers=valid).status_code == 200
    ads.operate.assert_called_once_with("status")
    monkeypatch.setattr(server, "mower_thread", None)
    assert not device_control.active
    assert client.post(url, json=payload, headers=valid).status_code == 200
    ads.operate.assert_called_with("apply_messages")
    for action in (
        "apply_channel_arknights",
        "apply_channel_onmyoji",
        "restore_channel",
        "apply_telemetry",
        "restore_telemetry",
        "apply_updates",
        "restore_updates",
    ):
        assert (
            client.post(url, json={"action": action}, headers=valid).status_code == 200
        )
        ads.operate.assert_called_with(action)
