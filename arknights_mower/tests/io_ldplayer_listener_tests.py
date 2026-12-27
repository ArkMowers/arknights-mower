"""LDPlayer binding through the production simulator with offline TCP tables."""

import ctypes
import socket
import struct
import subprocess
from types import SimpleNamespace

import pytest

from arknights_mower.tests.device_ldplayer_session_tests import (
    CHOSEN_BOOT,
    OTHER_BOOT,
    RUNNING,
    LDPlayerTransport,
)
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device import ldplayer_endpoint
from arknights_mower.utils.device.adb_client import server_process
from arknights_mower.utils.device.io_budget import device_io_budget
from arknights_mower.utils.device.ldplayer_endpoint import LDPlayerBindingError
from arknights_mower.utils.device.session_io import ProductionSimulator


def ipv4(port, address="127.0.0.1", pid=224, state=2):
    return struct.pack(
        "<I4sIIII", state, socket.inet_aton(address), socket.htons(port), 0, 0, pid
    )


def ipv6(port, address="::1", pid=224, state=2, scope=0):
    return struct.pack(
        "<16sII16sIIII",
        socket.inet_pton(socket.AF_INET6, address),
        socket.htonl(scope),
        socket.htons(port),
        bytes(16),
        0,
        0,
        state,
        pid,
    )


@pytest.fixture
def host(tmp_path, monkeypatch):
    transport = LDPlayerTransport(tmp_path)
    transport.boot_ids["emulator-5558"] = OTHER_BOOT
    host = SimpleNamespace(
        transport=transport, v4=[], v6=[], now=0, fallback=[], fail_v6=None
    )

    def query(buffer, size, ordered, family, table_class, reserved):
        assert (table_class, reserved) == (3, 0)
        if family == socket.AF_INET6 and host.fail_v6:
            return host.fail_v6()
        rows = host.v4 if family == socket.AF_INET else host.v6
        data = struct.pack("<I", len(rows)) + b"".join(rows)
        ctypes.cast(size, ctypes.POINTER(ctypes.c_uint32)).contents.value = len(data)
        if buffer is None:
            return 122
        assert len(buffer) == len(data)
        ctypes.memmove(buffer, data, len(data))
        return 0

    def run(argv, **options):
        if argv[0].endswith("powershell.exe"):
            assert "-OwningProcess 224 " in argv[-1]
            host.fallback.append(options["timeout"])
            return subprocess.CompletedProcess(argv, 0, b"::,17101\n", b"")
        return transport.run(argv, **options)

    monkeypatch.setattr(server_process, "_windows_api", lambda: (None, query))
    monkeypatch.setattr(ldplayer_endpoint, "os", SimpleNamespace(name="nt", environ={}))
    simulator = ProductionSimulator(
        run=run, probe=lambda timeout: 41, monotonic=lambda: host.now
    )
    host.inspect = lambda: simulator.inspect(transport.profile, 10)
    return host


def add_target(host, serial):
    host.transport.states[serial] = "device"
    host.transport.boot_ids[serial] = CHOSEN_BOOT


def test_ipv6_scope_and_port_use_network_byte_order(host):
    host.v6 = [ipv6(17101, "fe80::1", scope=12)]
    assert server_process.windows_process_listeners(224, remaining=lambda: 3) == [
        ("fe80::1%12", 17101)
    ]


def test_only_selected_vm_listeners_can_supply_drifted_endpoints(host):
    host.v4 = [ipv4(15001, pid=124), ipv4(15003, state=5), ipv4(15005, "192.0.2.1")]
    host.v6 = [ipv6(15007, pid=124), ipv6(15009, state=5), ipv6(15011, "::")]
    for serial in (
        "127.0.0.1:15001",
        "127.0.0.1:15003",
        "192.0.2.1:15005",
        "[::1]:15007",
        "[::1]:15009",
        "[::1]:15011",
        "emulator-15012",
    ):
        add_target(host, serial)
    assert host.inspect().serial == "[::1]:15011"
    host.v6.clear()
    host.v4.append(ipv4(15012, "0.0.0.0"))
    assert host.inspect().serial == "emulator-15012"
    assert host.transport.profile.last_serial == "emulator-5558"
    assert host.fallback == []
    commands = [argv for argv, _ in host.transport.calls]
    assert [a[2] for a in commands if a[1] == "-s"] == [
        "emulator-5558",
        "[::1]:15011",
        "emulator-5558",
        "emulator-15012",
    ]
    assert sum(a[1] == "list2" for a in commands) == 4


def test_matching_aliases_and_restarted_vm_still_prevent_binding(host):
    host.v4 = [ipv4(18200)]
    add_target(host, "127.0.0.1:18200")
    add_target(host, "emulator-18200")
    with pytest.raises(LDPlayerBindingError) as error:
        host.inspect()
    assert error.value.code == "endpoint_ambiguous"
    host.transport.listings = [RUNNING, RUNNING.replace("223,224", "223,225")]
    with pytest.raises(LDPlayerBindingError) as error:
        host.inspect()
    assert error.value.code == "binding_changed"
    assert host.fallback == []


@pytest.mark.parametrize("outer, expected", [(10, 1.75), (2, 0.75)])
def test_incomplete_ipv6_table_discards_ipv4_and_shares_query_budget(
    host, outer, expected
):
    host.v4 = [ipv4(17001)]
    add_target(host, "127.0.0.1:17001")
    add_target(host, "[::1]:17101")

    def fail_v6():
        host.now += 1.25
        return 5

    host.fail_v6 = fail_v6
    with device_io_budget(lambda: outer - host.now):
        assert host.inspect().serial == "[::1]:17101"
    assert host.fallback == [expected]
    assert all("127.0.0.1:17001" not in argv for argv, _ in host.transport.calls)


@pytest.mark.parametrize("missing_api", [False, True])
def test_missing_api_or_empty_tables_keep_the_powershell_query(
    host, monkeypatch, missing_api
):
    def unavailable():
        raise AttributeError("GetExtendedTcpTable")

    if missing_api:
        monkeypatch.setattr(server_process, "_windows_api", unavailable)
    add_target(host, "[::1]:17101")
    assert host.inspect().serial == "[::1]:17101"
    assert host.fallback == [3]


@pytest.mark.parametrize("reason", ["cancelled", "expired", "limit"])
def test_no_fallback_or_partial_binding_after_cancellation_timeout_or_overflow(
    host, reason
):
    host.v4 = [ipv4(17001)]
    add_target(host, "127.0.0.1:17001")

    def fail_v6():
        if reason == "cancelled":
            raise MowerExit
        host.now = 3
        return 5

    if reason == "limit":
        host.v6 = [ipv6(port) for port in range(18001, 18129, 2)]
    else:
        host.fail_v6 = fail_v6
    if reason == "cancelled":
        with pytest.raises(MowerExit):
            host.inspect()
    else:
        with pytest.raises(LDPlayerBindingError, match="监听端口") as error:
            host.inspect()
        assert error.value.code == "endpoint_unresolved"
    assert host.fallback == []
    assert all("127.0.0.1:17001" not in argv for argv, _ in host.transport.calls)
