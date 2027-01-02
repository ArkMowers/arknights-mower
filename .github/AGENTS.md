# CI Workflow Contract

Local contract for GitHub Actions under `.github/`. [mower-pre-push-checks](../.agents/skills/mower-pre-push-checks/SKILL.md) maps each job to its local counterpart.

## 1. Workflows

| Workflow | Trigger | Jobs |
| :--- | :--- | :--- |
| [代码格式检查与测试](workflows/format-check-and-test.yml) | Pushes to `alpha` and `main`, pull requests, manual runs | `changes` selects the scope; `ruff`, `prettier` (Oxfmt, Oxlint and ESLint), `frontend`, `actionlint` and the sharded `python-tests`, with the aggregate `unittest` job requiring every shard; `recognition-equivalence` runs with the backend scope, and `update-compatibility` and `android-compatibility` run when updater paths change |
| [文档格式、相对链接与禁用词检查](workflows/docs-consistency.yml) | Pushes to `alpha` and `main`, pull request events including `edited`, manual runs with an optional comparison base | `verify` runs `python scripts/verify_governance.py --ci` on the pull request head |
| [Test Docker Build and Runtime](workflows/docker-build-test.yml) | Pull requests into `alpha` that touch Docker inputs, manual runs | Builds and starts the Linux images |
| [Build and Push Mower Docker Image](workflows/docker-build.yml) | Created releases, manual runs | Publishes the image |
| [Prepare Release](workflows/prepare-release.yml) | Manual runs | Updates the selected branch, creates the tag and calls the release build |
| [Release & Prerelease](workflows/release-build.yml) | Version tags, workflow calls | Validates the release commit, packages Windows, Linux, macOS and Android, then publishes the release |
| [Upload PyPI](workflows/python-publish.yml) | Version tags | Publishes the Python package |
| [重跑未分配 runner 的 macOS 检查](workflows/rerun-unacquired-macos.yml) | CI completes, a schedule, or a manual run | Reruns an unacquired macOS compatibility job |

## 2. Changing Workflows

- **Job names**: Required checks refer to job names. Keep the `verify` job name `校验文档规范、相对链接与术语一致性`. The aggregate `unittest` job gives one stable result for every `python-tests` shard; keep it when the shard matrix changes.
- **Documentation-only changes**: The `code` filter of the `changes` job excludes Markdown and images, so such changes run only the documentation check. Manual runs and pull requests reaching the 3,000-file API limit run every check.
- **Python scope**: [ci_test_scope.py](../scripts/ci_test_scope.py) decides whether backend suites run and splits test files into shards; changes limited to `ui/src/` run only the frontend contract tests it lists. Each full regression shard uses two pytest-xdist workers and keeps each file together. The frontend-only subset runs in one process. Change the selector lists together with [their tests](../scripts/tests/ci_test_scope_tests.py).
- **Comparison history**: The documentation check checks out the pull request head with full history, so the governance comparison uses the real common ancestor; keep both when editing it, as described in [policy comparison history](../scripts/README.md#policy-comparison-history).
- **Focused tests**: [release_workflow_tests.py](../scripts/tests/release_workflow_tests.py) reads the format, prepare-release and release workflows, [rerun_unacquired_macos_tests.py](../scripts/tests/rerun_unacquired_macos_tests.py) reads the macOS retry workflow, and [the governance regressions](../arknights_mower/tests/verify_governance_tests.py) read the documentation workflow. Run the affected file after editing a workflow; `actionlint` lints syntax in CI. Keep the retry workflow on the default branch.

## 3. Controlled Language

- Workflow, job and step names keep their existing language; comments state current behavior.
