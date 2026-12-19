---
format: decision
title: Generated Claude Code Skill Entries
status: implemented
category: process
date: 2026-12-02
---

# Generated Claude Code Skill Entries

## Problem

Repository skills live in `.agents/skills/` and are reached through links in the agent instructions. Claude Code lists project skills only from `.claude/skills/`, so its sessions showed no Mower skill, and rules such as writing PR text with mower-pr depended on the agent opening the right link first. Git for Windows checks out symbolic links as plain files unless symbolic-link support is enabled, and some agent sessions read a Windows clone through a mounted drive.

## Decision

[verify_agent_instructions.py](../../../../scripts/verify_agent_instructions.py) with `--write` generates one entry per skill at `.claude/skills/<name>/SKILL.md`. An entry copies the skill's `name`, `description` and the Claude Code invocation keys from its frontmatter, then links to the repository skill, which remains the only home of its instructions and references. The governance check fails when an entry is missing, stale or has no skill; `--write` removes only generated entries whose skill is gone and leaves hand-written entries in place.

## Alternatives considered

- **A `.claude/skills` symlink to `../.agents/skills`** needs no generator, but a Windows clone without symlink support checks it out as a small text file, and Claude Code then finds no skills without reporting an error.
- **Copying each skill into `.claude/skills`** works everywhere but keeps a second copy of every instruction and reference that must stay equal to the first.
- **Relying on links from the agent instructions** keeps one location, but skill descriptions never reach the session's skill list.

## Consequences

Claude Code lists every repository skill on every platform, and each invocation reads the repository skill with one extra file read. Adding, renaming or redescribing a skill requires regenerating the entries, which the governance check enforces. Domain concepts and the glossary are unchanged.

## Verification

The [governance regressions](../../../../arknights_mower/tests/verify_governance_tests.py) cover generation, the link back to the skill, stale and orphaned entries, protection of hand-written entries, and agreement between every committed entry and its skill. On 2026-12-02 a running Claude Code desktop session listed all fifteen repository skills after the entries were generated, and invoking mower-archive-agent-notes loaded its entry, which pointed to the repository skill. Other Claude Code versions and platforms were not observed.
