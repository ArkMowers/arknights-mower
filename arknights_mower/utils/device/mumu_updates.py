"""Manage one outbound Windows Firewall rule for the MuMu updater."""

import subprocess

from arknights_mower.utils.device import mumu_windows


class FirewallError(Exception):
    pass


# Both processes resolve the machine installation themselves. Nothing from the
# request, the user's registry or the application directory enters the command.
_RULE = r"""
$ErrorActionPreference = 'Stop'
$env:PSModulePath = [IO.Path]::Combine($PSHOME, 'Modules')
$name = 'Mower.MuMu.Updater'
$label = 'Mower - MuMu updater'
$marker = 'Mower MuMu updater: '
function Get-MowerRule($store) {
    $rules = @(Get-NetFirewallRule -PolicyStore $store -Name 'Mower.MuMu.Updater*' |
        Where-Object { $_.Name -eq $name })
    if (!$rules.Count) { return }
    $rule = $rules[0]
    $application = $rule | Get-NetFirewallApplicationFilter
    $app = $application.Program
    $service = ($rule | Get-NetFirewallServiceFilter).Service
    $alias = ($rule | Get-NetFirewallInterfaceFilter).InterfaceAlias
    $interface = ($rule | Get-NetFirewallInterfaceTypeFilter).InterfaceType
    $addresses = $rule | Get-NetFirewallAddressFilter
    $ports = $rule | Get-NetFirewallPortFilter
    if ($rules.Count -ne 1 -or $rule.PolicyStoreSourceType -ne 'Local' -or
        $rule.DisplayName -cne $label -or $rule.Description -ne ($marker + $app) -or
        $app -notmatch '^[A-Z]:\\(?:[^:*?%]+\\)?nx_main\\MuMuNxUpdater\.exe$' -or
        ($application.Package -and $application.Package -ne 'Any') -or
        $service -ne 'Any' -or $alias -ne 'Any' -or $interface -ne 'Any' -or
        $ports.Protocol -ne 'Any' -or $addresses.LocalAddress -ne 'Any' -or
        $addresses.RemoteAddress -ne 'Any' -or
        $rule.Direction -ne 'Outbound' -or $rule.Action -ne 'Block' -or
        $rule.Profile -ne 'Any' -or $rule.Enabled -ne 'True') { exit 12 }
    return $rule
}
$owned = Get-MowerRule 'PersistentStore'
"""

_TARGET = r"""
function Unavailable($code) {
    if ($owned) { exit 14 }
    exit $code
}
function Get-Updater {
    foreach ($view in 'Registry64','Registry32') {
        $hive = [Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine', $view)
        foreach ($product in 'MuMuPlayer','MuMuPlayer-12.0') {
            $key = $hive.OpenSubKey('SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\' + $product)
            if (!$key) { continue }
            $root = $key.GetValue('InstallLocation', '', 'DoNotExpandEnvironmentNames')
            if ($root -notmatch '^[A-Z]:\\[^:*?%]+$') { continue }
            $path = [IO.Path]::Combine($root, 'nx_main\MuMuNxUpdater.exe')
            if (![IO.File]::Exists($path)) { continue }
            $file = [IO.FileInfo]::new($path)
            if ($file.Attributes -band [IO.FileAttributes]::ReparsePoint) { Unavailable 11 }
            for ($dir = $file.Directory; $dir; $dir = $dir.Parent) {
                if ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) { Unavailable 11 }
            }
            $file.FullName
        }
    }
}
$paths = @(Get-Updater | Select-Object -Unique)
if ($paths.Count -ne 1) { Unavailable 11 }
$program = $paths[0]
$policy = New-Object -ComObject HNetCfg.FwPolicy2
if ($policy.LocalPolicyModifyState -eq 1) { Unavailable 15 }
foreach ($profile in 1,2,4) {
    if (($policy.CurrentProfileTypes -band $profile) -and
        !$policy.FirewallEnabled($profile)) { Unavailable 13 }
}
"""

_STATUS = (
    _RULE
    + _TARGET
    + r"""
$active = Get-MowerRule 'ActiveStore'
if (!$owned) {
    if ($active) { exit 12 }
    exit 0
}
if ($owned.Description -ne ($marker + $program) -or !$active -or
    $active.Description -ne $owned.Description -or
    $active.EnforcementStatus -notcontains 'Enforced') { exit 14 }
exit 10
"""
)

_APPLY = (
    _RULE
    + _TARGET
    + r"""
if ($owned -or (Get-MowerRule 'ActiveStore')) { exit 12 }
$params = @{
    PolicyStore = 'PersistentStore'
    Name = $name
    DisplayName = $label
    Description = $marker + $program
    Program = $program
    Direction = 'Outbound'
    Action = 'Block'
    Enabled = 'True'
    Profile = 'Any'
}
New-NetFirewallRule @params
exit 0
"""
)

_RESTORE = (
    _RULE
    + r"""
if ($owned) { $owned | Remove-NetFirewallRule }
if (Get-MowerRule 'PersistentStore') { exit 12 }
exit 0
"""
)

_ERRORS = {
    11: "未找到唯一的 MuMu 更新器，请检查安装目录。",
    12: "同名防火墙规则已存在或已被修改，请在 Windows 防火墙中核对。",
    13: "当前网络未启用 Windows 防火墙。",
    15: "当前组策略不允许使用本地防火墙规则。",
}


def inspect() -> dict:
    try:
        directory = mumu_windows.system_directory()
        code = subprocess.run(
            [
                str(directory / "WindowsPowerShell/v1.0/powershell.exe"),
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                _STATUS,
            ],
            cwd=directory,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=12,
            check=False,
        ).returncode
    except (OSError, subprocess.TimeoutExpired):
        code = -1
    if code in (0, 10):
        return {"state": "applied" if code else "available"}
    if code == 14:
        return {"state": "interrupted", "reason": "原有规则未生效，请移除后重新检测。"}
    return {
        "state": "blocked",
        "reason": _ERRORS.get(code, "无法读取 Windows 防火墙规则。"),
    }


def update(enable: bool):
    current = inspect()
    if current["state"] == "blocked":
        raise FirewallError(current["reason"])
    if enable and current["state"] == "interrupted":
        raise FirewallError(current["reason"])
    if current["state"] == ("applied" if enable else "available"):
        return
    code = mumu_windows.run_elevated(_APPLY if enable else _RESTORE)
    if code:
        raise FirewallError(
            _ERRORS.get(code, "无法修改 Windows 防火墙规则，请重新检测。")
        )
