# Dobby

Dobby is a Codex-driven assistant workspace for skill-based document automation.
This repository is expected to be driven only by agents; human edits should be limited to reviewing, configuring, and adding repo-local skills.

## What is here

- [`server/`](server/README.md): Dobby on the home server. He works on GitHub issues labelled `dobby` with a local model and opens draft pull requests. Settings are in [`server/config.env`](server/config.env).
- [`.agents/skills/`](.agents/skills): skills for document automation, such as PDF tools.
