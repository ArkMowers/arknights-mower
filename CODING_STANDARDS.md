# Coding Standards & Review Contracts

<a id="1-core-invariants"></a>

## 1. Core Contracts

### Transient vs Persisted Isolation

Configuration models (`DeviceProfile`, `Conf`) persist only explicit user selections. Discovery results and the current Device Session state remain transient in memory.

### Target Rebinding Clears Endpoints

Changing preset, installation directory, manager path, configuration path, or instance identifier must immediately clear `last_serial` to prevent stale endpoint reuse.

### Failure Preserves Target Identity

Discovery, preflight, or recovery failure must never silently alter persistent configuration or automatically fallback to another online device on the host.

### IPC Pair Cohesion

MuMu IPC screenshot backend and touch backend must be selected together; neither may be used without the other.

### Shared ADB Guard

Socket-level protocol negotiation must verify shared ADB server state before running CLI operations; implicit `kill-server` invocations are strictly prohibited.

### Concept Impact Review

Changes affecting scheduling, device control or configuration assess domain-concept names, meanings, boundaries and relationships. Changed concepts require synchronized definitions in `CONTEXT.md` and `CONTEXT.zh.md` after [explicit glossary approval](AGENTS.md#4-global-execution-constraints); unchanged concepts complete this check without glossary edits. Behavioral rules and implementation contracts follow the [documentation routing rules](.agents/skills/mower-doc/references/doc-hierarchy.md#routing-rules).

<a id="2-subsystem-invariants"></a>

## 2. Subsystem Contracts

Backup transitions follow [Backup Refresh Continuity](docs/subsystems/base-scheduler.md#backup-refresh-continuity), preserving applicable refresh rules until the physical arrangement completes.

MAA updates follow **MirrorChyan No Update** in the [MAA integration description](docs/subsystems/maa-integration.md#mirrorchyan-no-update), preserving the current installation and loaded core when no newer release is available.

- **[INV-REC-07] Complete LMD Amount**: Depot LMD quantities use the complete integer count returned by Skland; game-side quantity OCR is not used for LMD. See the [depot recognition description](docs/subsystems/depot-recognition.md).

Business rules are defined once in their owning [subsystem contracts](docs/subsystems/), with behavior names, stable links and focused tests. Use the [task entry points](docs/architecture.md#2-find-the-implementation-and-verification) to locate the relevant source and verification boundary.

The workshop follows [committed inventory refresh and read-only crafting status](docs/subsystems/growth-planning.md#crafting-refresh-and-status). Automatic admission uses known mood sufficient for one batch while preserving reservations and manual thresholds.

New guarantees use behavior names and direct contract links. Historical identifiers are frozen in `scripts/legacy_invariant_ids.json` solely for existing decision metadata; historical records retain their original format and references.

The growth UI follows [Bounded Page Loading](docs/subsystems/growth-planning.md#bounded-page-loading): overview loading omits material graphs, rendered card count and retained details have explicit bounds, and stale requests cannot replace the current selection. Existing material accounting and transient-state isolation remain binding.

The building-skill page follows [Read Only Base Groups](docs/subsystems/base-scheduler.md#read-only-base-groups) and [Isolated Group Estimates](docs/subsystems/base-scheduler.md#isolated-group-estimates), keeping bundled definitions, temporary estimates and synchronized conditions separate from Scheduling Plans and browser storage.

Fiammetta mood curves follow [Aligned Charging History](docs/subsystems/base-scheduler.md#aligned-charging-history), with both query paths covered by focused offline tests.

AI primary staffing follows [Owned Read-Only Staffing](docs/subsystems/ai-assistant.md#owned-read-only-staffing), preserving actual ownership, unlocked skill stages and saved state.

## 3. Concurrency & Resource Lifecycle

- **Monotonic Deadline Budgets**: All external process invocations, socket I/O, and manager commands must operate within a bounded deadline (e.g., `COMMAND_TIMEOUT`, `DISCOVERY_TIMEOUT`, `RecoveryPolicy.timeout`).
- **Guaranteed Compensation**: Resources acquired during execution (temporary screen overrides, child processes, socket ports, lock files) must register compensation actions to ensure cleanup on normal completion, errors, or application shutdown. The [Independent Shared OCR](docs/subsystems/recognition.md#independent-shared-ocr) coordinator and its model worker are an explicit exception: the coordinator compensates its own worker. A requesting instance only reaps the launched process's exit status and must not close the shared service as its own child process. Only the registered software-update shutdown path stops it.
- **Controlled Verdicts**: Subsystem failures must be classified into structured domain results (`ReadinessResult`, `PreflightError`, `SessionFailure`) with actionable remedy codes rather than raising unhandled process exits.

## 4. Code Cleanliness & Smells

- **Single Source of Truth**: Every domain concept must have a single authoritative definition and storage location.
- **No Issue References**: Agent-authored commit messages, code comments and technical documentation must not contain issue tracker numbers (`#xxx`). GitHub-generated default PR merge messages follow [PR merge defaults](.agents/skills/mower-commit/SKILL.md#pr-merge).
- **Bounded Collections**: In-memory logs, frame queues, and discovery results must have explicit capacity limits and eviction policies.
- **Explicit Imports**: Avoid wildcard imports (`from module import *`). Use explicit symbol imports.
- **Evidence for Scheduling Waits**: A runtime mismatch alone does not justify a new timer, repeated polling or stopping automation. Apply the [runtime task failure contract](docs/subsystems/base-scheduler.md#211-runtime-task-failure), retain unfinished work and verify progress with unchanged-state and dependency-release cases.

## 5. Verification Discipline

- **Targeted Unit Testing**: Run only focused unit test suites during development (e.g., `device_session_tests.py`, `deviceSettings.test.js`). Full integration runs against live devices are reserved for isolated environments.
- **Hermetic Unit Tests**: Isolate external device processes, network sockets and user filesystem state for deterministic offline execution. Persistence tests may exercise real file or database operations in isolated temporary locations managed by the test lifecycle.
- **Independent Expectations**: Derive expected results from the governing contract, confirmed examples or independent calculations. Avoid reproducing the production algorithm or using the behavior under test to generate its own expected result.
- **Business Logic Under Test**: Use test doubles to control external I/O, time, faults and race conditions while keeping the business decisions covered by the guarantee real. Interaction arguments, prohibited calls, counts and necessary ordering are valid assertions when they belong to that contract.
- **Fault Detection**: Choose assertions that would fail for a plausible violation of the tested contract. Check the relevant result, state, persistence, exception or side effect; a presence check is sufficient when presence itself is the guarantee. For reproducible defects, observed failure before the repair and success after it provide direct evidence when readily available.

Apply these principles during test design and review without requiring a per-test record, a fixed case count or a mutation-testing run. Coverage and passing tests provide evidence, not proof of correctness.

## 6. Application Logging

<a id="shared-logger"></a>
**Shared logger**: Python modules that emit application logs use the shared logger from `arknights_mower.utils.log`:

```python
from arknights_mower.utils.log import logger
```

Application log calls use this object, including diagnostics otherwise written with `print()` or framework loggers such as `current_app.logger`. Do not create a module logger with `logging.getLogger(__name__)` or use root logging calls such as `logging.info()`. Runtime file logging, frontend delivery and child-process forwarding attach to the shared logger; an independent module logger does not reach those handlers.

When an eager import creates a circular dependency, import the shared logger inside the calling function after logging initialization, or use an existing logger injection point supplied with the shared logger. Do not bypass the rule by creating another logger. Handler configuration remains owned by `utils/log.py`.

Two exceptions remain. The offline analysis paths `agent/missed_order.py` and `agent/tools/analyze_missed_order.py` keep their `_get_logger()` fallback: they prefer the shared logger and fall back to a module logger if importing it fails, so diagnostics cannot prevent an analysis result; new application modules do not copy this fallback. Machine-readable stdout, build-tool output and the detached standard-library updater's `update.log` stream keep the output their consumers require, usable without importing the application runtime or changing protocol payloads.

Assign a level to each log call by what the line records and who reads it. The rule follows the MAA Integration Subsystem convention in the [Arknights Mower System Architecture](docs/architecture.md): task-chain transitions and whitelisted milestones reach the runtime log; recurring telemetry stays at DEBUG.

| Level   | Records                                                                                                                                                                            | Reader                                          |
| ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------- |
| DEBUG   | Recurring telemetry, repeated identical scenes, procedural steps, parameters and internal identifiers.                                                                             | Developers, in runtime.log.                     |
| INFO    | Progress and outcomes the user cares about, in Chinese prose: a task starts or ends, the schedule really advances, the scene changes.                                              | Users, in the WebUI live log; also runtime.log. |
| WARNING | An abnormal situation that the program recovers from or skips, and that the user should notice. Identical repeats are rate-limited. A call site can opt into screenshot archiving. | Users and developers.                           |
| ERROR   | A task or flow failed. On a visual path the record archives screenshots before and after the failure.                                                                              | Users and developers.                           |

A message that only a developer can act on never logs above DEBUG, even when it is in Chinese. When the frontend needs the room or the operator list, the call passes them in `extra` (`log_room`, `log_agents`), delivered as `room` and `agents`, rather than leaving the frontend to parse them from `msg`. The message text may still name the operators and the room's display name for readers, for example `安排干员：但书 → B101`. The [Web Access subsystem description](docs/subsystems/web-access.md#live-log-records) defines the record fields.
