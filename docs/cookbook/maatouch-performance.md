# Measuring MaaTouch Call Overhead

The [Device Control contract](../subsystems/device-control.md#3-subsystem-invariants) owns Shared ADB Guard, uncertain input and resource cleanup behavior. This recipe measures host overhead without connecting to a device.

## Reproduce the comparison

1. Use Python 3.12 with the repository's runtime dependencies. The harness compares baseline and working-tree `session.py` and `adb_client/server.py`. It requires `maatouch/core.py`, `maatouch/command.py`, `manager_io.py` and `io_budget.py` to match the baseline because both sides use those current callers and execution helpers. A mismatch stops the comparison.
2. Run the offline comparison from the repository root:

   ```powershell
   python scripts/benchmark_maatouch.py --baseline 58122131 --iterations 40 --pipe-delay-ms 1 --output maatouch-benchmark.json
   ```

3. To measure local ADB version execution as well, add `--adb` with an absolute path to a trusted installed native ADB executable. This runs only `adb version`; the shared-server socket probe is replaced. For the recorded Windows measurement:

   ```powershell
   python scripts/benchmark_maatouch.py --baseline 58122131 --iterations 40 --pipe-delay-ms 1 --adb E:/adb/adb.exe --output maatouch-benchmark.json
   ```

4. Compare medians, p95 values and process counts. The output resolves the baseline to a full commit, records hashes of the harness and compared/shared Python sources, and includes the optional ADB executable's name, size, protocol and content hash. Python source hashes use UTF-8 with LF newlines. Both comparisons run before samples followed by after samples, without warmup; each local-version side begins with an empty process-local cache. The pipe cases replace process startup, pipes, installation checks and the ADB guard, retain real gesture waits and disable logging. Each header-line read and command write waits for the configured simulated delay. These samples exclude Android startup, transport latency, scene recognition, screenshots and solver waits. Operating-system scheduling and fixed sample order remain sources of variation.
5. Run the focused regressions below. A faster sample does not establish correct failure classification or cleanup:

   ```powershell
   python -m pytest arknights_mower/tests/adb_version_cache_tests.py arknights_mower/tests/adb_server_tests.py arknights_mower/tests/adb_shared_transport_tests.py arknights_mower/tests/device_maatouch_io_tests.py arknights_mower/tests/device_maatouch_tests.py arknights_mower/tests/device_touch_tests.py arknights_mower/tests/device_owned_resources_tests.py arknights_mower/tests/device_shutdown_tests.py -q
   ```

## Recorded evidence: 2026-10-10

The 2026-10-10 comparison uses upstream `alpha` commit `58122131` as its baseline. Both sides use the baseline callers and execution helpers. The measured optimized sources are identified by their hashes in the benchmark output. The [raw benchmark output](maatouch-benchmark-20261010.json) records Windows, Python 3.12.10 and 40 samples per case. Its local ADB executable metadata records 2,583,552 bytes and protocol 41.

| Case | Before median | After median | Reduction | Before / after p95 |
| :--- | ---: | ---: | ---: | ---: |
| Local version guard after its first sample; socket probe replaced | 66.655 ms | 7.617 ms | 88.6% | 77.892 / 8.415 ms |
| Simulated handshake, send and close | 21.347 ms | 4.448 ms | 79.2% | 22.328 / 5.126 ms |
| Simulated tap including its existing wait | 72.107 ms | 55.199 ms | 23.4% | 74.385 / 55.940 ms |
| Simulated 100 ms swipe including its existing waits | 296.010 ms | 260.259 ms | 12.1% | 297.606 / 262.183 ms |

In the local-version comparison, the baseline executes 41 version processes and the optimized source executes one across the first guard and 40 subsequent guards. The first sample is 64.422 ms for the baseline and 78.629 ms for the optimized source. The first measured guard follows version calibration and executable-content hashing, so it excludes operating-system cold startup. The after samples include executable-content hashing and file-identity checks. The pipe comparison creates 120 simulated processes and performs 120 guards on each side. Each operation uses its own process. The two sections measure separate costs and their reductions cannot be added into an end-to-end claim.

The [2026-10-09 output](maatouch-benchmark-20261009.json) records a separate comparison against `3c3ce4e0`. Its shared callers and execution helpers come from that baseline, and its source hashes identify the measured inputs.

## Scope and limits

The measured local-version reduction comes from reusing the protocol version of an unchanged native executable. Every guard still observes the shared server. The bounded cache, content verification, unsupported-file behavior and failure rules belong to the [Device Control contract](../subsystems/device-control.md#3-subsystem-invariants). MaaTouch command completion wakes the caller directly. The command wait still checks the Recovery Budget periodically.

Each gesture still owns and closes its MaaTouch process. Cross-gesture reuse requires additional evidence for remote completion, contact state, recovery and shutdown ownership.

Measured gestures include the 50 ms wait per publish and all requested `w` waits. Batching or removing those waits would change contact timing, which this benchmark does not verify on Android. Movement commands within a phase are batched. The benchmark does not evaluate the indexing of unequal swipe segment durations.

There is no live-device after measurement. Actual gains depend on executable size, cache eligibility, filesystem speed, pipe scheduling, Android startup and solver waits. Hash verification catches same-size in-place updates that restore modification time; it does not lock the executable through the subsequent operating-system process launch. Filesystem and process creation retain their operating-system interruptibility limits.
