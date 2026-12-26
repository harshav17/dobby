# Agent Instructions

This repository is expected to be driven only by agents. Keep changes small, explicit, and easy for a human reviewer to inspect.

## Skills

Only use skills whose `SKILL.md` lives under `./.agents/skills/`.

Do not use skills from `$CODEX_HOME/skills`, `$CODEX_HOME/skills/.system`, plugins, remote repositories, or installed/global skills for work in this repository.

If a requested skill is not present under `./.agents/skills`, say it is unavailable locally. When using a skill, read `./.agents/skills/<skill-name>/SKILL.md` first.

## Server agent

`server/` runs on the home server with access to its owner's GitHub login. This repo is public, so never commit tokens, keys or anything from `/etc/issue-agent.env`. Keep these limits: draft pull requests only, only issues and comments by the allowed users, no GitHub or Claude login inside the worker container, and a reviewer that can only read.

`server/dobby/skills/` holds instructions for Dobby's own developer and reviewer, not skills for working on this repo. Keep each under about a page.

Tests: `python3 -m unittest discover server/tests`
