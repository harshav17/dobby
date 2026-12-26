"""Has Claude Code review a change, in a throwaway container that can read the code but not change or run it.

The container gets the Claude sign-in and nothing else: no GitHub token, and no way into the worker.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import NamedTuple

import runner
from log import log

ENV = os.environ
IMAGE = ENV.get("REVIEW_IMAGE", "issue-agent-reviewer")
SKILL = Path(__file__).parent / "skills/reviewer.md"
SCHEMA = {
    "type": "object",
    "properties": {
        "approved": {"type": "boolean"},
        "review": {"type": "string"},
        "closeness": {"type": "integer", "minimum": 1, "maximum": 5},
        "gap": {"type": "string"},
    },
    "required": ["approved", "review", "closeness", "gap"],
}


class Review(NamedTuple):
    approved: bool
    text: str
    closeness: int  # 1 to 5, how close the change is to a real solution; skills/reviewer.md says what each means
    gap: str  # the main thing that kept it from a 5


class Unavailable(Exception):
    """There is no review. The message says why, in words fit for the pull request."""


def write_prompt(task, result, earlier):
    parts = [
        "Review the change in change.patch. The project with the change applied is in repo/.",
        "<issue>\n" + task + "\n</issue>",
        "<developer_summary>\n" + result.summary + "\n</developer_summary>",
        "<checks>\n" + result.checks.report() + "\n</checks>",
    ]
    if earlier:
        parts.append("<your_earlier_review>\n" + earlier + "\n</your_earlier_review>")
    return "\n\n".join(parts)


def review(folder, checkout, task, result, earlier=""):
    if not ENV.get("CLAUDE_CODE_OAUTH_TOKEN"):
        raise Unavailable("Claude isn't signed in on the server")

    # A fresh copy, so nothing the worker left behind besides the patch reaches the reviewer
    desk = folder / "review"
    shutil.rmtree(desk, ignore_errors=True)
    desk.mkdir()
    runner.git("clone", "-q", "--no-hardlinks", str(checkout), str(desk / "repo"), cwd=folder)
    runner.git("apply", "--binary", str(result.patch), cwd=desk / "repo")
    shutil.copy(result.patch, desk / "change.patch")

    cmd = [
        "docker", "run", "--rm", "-i", "--name", runner.REVIEW_CONTAINER,
        "--user", f"{os.getuid()}:{os.getgid()}",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only", "--tmpfs", "/tmp:mode=1777",
        "--pids-limit", "512", "--memory", "4g",
        "-v", f"{desk}:/review:ro", "-e", "CLAUDE_CODE_OAUTH_TOKEN",
        IMAGE,
        "--print", "--model", ENV.get("REVIEW_MODEL", "claude-opus-5-5"),
        "--restricted", "--safe-mode", "--strict-mcp-config", "--tools", "Read,Grep,Glob",
        "--permission-prompts", "none", "--no-session-persistence",
        "--append-system-prompt", SKILL.read_text(),
        "--output-format", "json", "--json-schema", json.dumps(SCHEMA),
    ]  # fmt: skip
    env = {k: v for k, v in ENV.items() if k not in ("GITHUB_TOKEN", "MODEL_API_KEY")}
    minutes = int(ENV.get("REVIEW_MINUTES", "20"))
    try:
        p = subprocess.run(cmd, env=env, input=write_prompt(task, result, earlier), timeout=minutes * 60,
                           capture_output=True, text=True, errors="replace")  # fmt: skip
    except subprocess.TimeoutExpired:
        runner.stop()
        raise Unavailable(f"Claude didn't finish within {minutes} minutes")
    try:
        answer = json.loads(p.stdout)
    except ValueError:
        answer = {}
    verdict = answer.get("structured_output")
    if answer.get("is_error") or not verdict:
        reason = str(answer.get("result") or "")
        log(f"no review: {runner.clean(reason or p.stderr or p.stdout).strip()[-600:]}")
        if any(s in reason.lower() for s in ("log in", "login", "authenticat", "bearer")):
            raise Unavailable("Claude's sign-in on the server is missing or has expired")
        if "limit" in reason.lower():
            raise Unavailable("Claude's usage limit was reached")
        raise Unavailable("Claude didn't give an answer. The details are in the server's log")
    text, gap = runner.clean(verdict["review"].strip()), runner.clean(verdict["gap"].strip())
    return Review(verdict["approved"] is True, text, verdict["closeness"], gap)
