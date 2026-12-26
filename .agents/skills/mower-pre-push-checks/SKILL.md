---
name: mower-pre-push-checks
description: Use before pushing an Arknights Mower branch, marking a PR ready for review or claiming that checks pass, to select the smallest local checks that cover the outgoing change and report them; CI keeps the full matrix. Not for designing behavior tests or writing PR text.
compatibility: Requires an Arknights Mower checkout and its repository contracts; this is a repository-local skill, not a standalone distribution.
---

# Mower Pre-Push Checks

## Inputs and Output

Inputs: the outgoing change measured against its verified base, and the checks already run on the current tree. Output: each selected check run once with its result, plus the checks left to CI or not run, reported separately. Test design for a behavior change belongs to [mower-define-invariant](../mower-define-invariant/SKILL.md); this skill selects and runs the outgoing checks.

## 1. Establish the Outgoing Scope

```bash
git status --short --branch
git diff --name-status <base>...HEAD
git diff --cached --name-status
git diff --name-status
git ls-files --others --exclude-standard
```

Use the PR base or the branch point verified from the remote, not a guessed default branch. Untracked files are outgoing once added. After a merge or rebase onto a new base, recompute the scope and rerun only the checks that the combined change invalidates.

## 2. Select Checks by Surface

Run commands from the repository root unless noted; use `python3` where `python` is unavailable.

| Changed surface | Local check | CI counterpart |
| :--- | :--- | :--- |
| Python behavior | Focused files from the [test navigation](../../../arknights_mower/tests/README.md): `python -m pytest <files> -q` | `python-tests` shards chosen by [ci_test_scope.py](../../../scripts/ci_test_scope.py) |
| Python formatting | `python -m ruff check <files>` and `python -m ruff format --check <files>` | `ruff` job on the whole tree with the latest Ruff |
| `ui/` sources | From `ui/`: `npm test -- <test files>` chosen through the [frontend development guide](../../../ui/README.md#修改入口与定向验证), then `npx prettier --check <changed .js and .vue files>` | `prettier` job with `prettier@latest`; `frontend` job runs `npm test` and `npm run build` |
| Shared mood calculation | From `ui/`: `node ../scripts/build_mood_runtime.mjs --check` | `frontend` job |
| Documents, records, skills, `AGENTS.md` | `python scripts/verify_governance.py --quick --base <base>`; a full run when the glossary or the checkers change | `docs-consistency` job, always in full |
| Added, renamed or redescribed skill | `python scripts/verify_agent_instructions.py --write`, then the governance check | `docs-consistency` job |
| Governance scripts | `python -m pytest arknights_mower/tests/verify_governance_tests.py` | `python-tests` shards |
| Workflows under `.github/` | Read [the CI contract](../../../.github/AGENTS.md) for job names and triggers | `actionlint` job |
| PR title or body | `python scripts/verify_pr_metadata.py --pr-json <draft.json>` | `docs-consistency` job on PR events |

The local Prettier comes from `ui/package.json` and can differ from `prettier@latest` in CI; treat a local pass as strong but not identical evidence. Full platform matrices, Android packaging and recognition equivalence stay with CI; run them locally only on request or to diagnose a CI failure.

## 3. Run Once and Report

1. Run each selected check once on the final tree. Do not repeat a passing check because a commit or push follows; rerun only checks that later edits invalidate.
2. Do not push with a failing relevant check. When a failure looks specific to the environment, record the command, the failing test and the platform difference, and state why CI is expected to differ. Bypass a hook only when the user agrees.
3. Report commands actually run with their results, then the checks left to CI or skipped with the reason. A command listed here is not evidence until it has run.

## 4. After Pushing

Confirm that the remote ref matches local `HEAD`, then read the PR checks. Report pending checks as pending and inspect a failure before attributing it to the environment. Documentation-only changes skip the code jobs by design; see [the CI contract](../../../.github/AGENTS.md).

## Completion

Every outgoing surface has a selected check that ran once or an explicit reason it did not, and results distinguish local evidence, CI evidence and checks not yet run.
