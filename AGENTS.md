# Arknights Mower Agent Directives

Start with the request and the affected files. Read the relevant subtree instructions and follow links as needed.

## 1. Authoritative Context Pointers

- [Arknights Mower Coding Standards](CODING_STANDARDS.md) define shared behavior, resource lifecycles and verification requirements.
- [Arknights Mower System Architecture](docs/architecture.md) maps subsystems to implementation and verification owners.
- [Arknights Mower Subsystem Descriptions](docs/subsystems/) define behavior and interfaces.
- [Arknights Mower Development and Troubleshooting Guide](docs/cookbook/) covers procedures. See [Incident Postmortems](docs/postmortem/) for past failures.
- [Arknights Mower Domain Glossary](CONTEXT.md) ([中文](CONTEXT.zh.md)) defines project terms and document names.

## 2. Subtree Local Contracts

- [Backend](arknights_mower/AGENTS.md) and [source map](arknights_mower/README.md)
- [Frontend](ui/AGENTS.md) and [UI conventions](.agents/skills/mower-ui/SKILL.md)
- [Documentation](docs/AGENTS.md) and [document map](docs/README.md)
- [Decision records](.agents/notes/AGENTS.md)
- [CI workflows](.github/AGENTS.md)

## 3. Standard Development Workflow

Use the [Arknights Mower Agent Workflow](.agents/AGENTS.md#1-task-selection) to select work and checks for the task. For formal text, apply the [prose rules](.agents/skills/mower-prose-standard/SKILL.md) and relevant bilingual terms. Reuse sources already checked for the same scope and version.

Use [mower-pr](.agents/skills/mower-pr/SKILL.md) for PR titles and bodies. Before pushing or reporting passing checks, select the relevant [commands and CI counterparts](.agents/skills/mower-pre-push-checks/SKILL.md#2-select-checks-by-surface).

## 4. Global Execution Constraints

- Run focused offline tests only. Never run full integration suites against live devices.
- Keep issue numbers out of agent-authored commits, code, docstrings, Markdown and filenames. Preserve GitHub's [default merge messages](.agents/skills/mower-commit/SKILL.md#pr-merge).
- Link decision records directly. Do not maintain a central note index.
- Before editing or creating `CONTEXT.md` or `CONTEXT.zh.md`, show the exact proposed wording or diff and explain its meaning and purpose. Obtain explicit user approval for that text. Prior approval of the same text remains valid. Implementation requests, reviews and automated checks do not grant approval.
- Keep software update state and temporary workspaces in the [designated cache](docs/subsystems/software-update.md#15-update-cache-storage).
- Follow the [scheduler failure rules](docs/subsystems/base-scheduler.md#211-runtime-task-failure). A mismatch alone never justifies a delay, polling or stopping automation. Retain the task, remaining work and timestamp. Release dispatch and require new evidence or a changed arrangement before retrying an exhausted failure. Preserve justified wait bounds, reject known invalid configurations during validation and test unchanged dispatch and dependency release.
