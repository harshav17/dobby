"""Runs one attempt at a coding job with the local model, in a throwaway container.

It gets a checkout and a prompt, and gives back a summary, a patch and the result of the checks. It knows
nothing about where the job came from or where the result goes.
"""
import os
import shutil
import stat
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import NamedTuple

ENV = os.environ
CONTAINER = "issue-agent-job"
REVIEW_CONTAINER = "issue-agent-review"
IMAGE = ENV.get("IMAGE", "issue-agent-worker")
SECRETS = ("GITHUB_TOKEN", "MODEL_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")


class Failed(Exception):
    """A failure worth telling the user about."""


class Checks(NamedTuple):
    passed: bool | None  # None if there was nothing to run
    commands: str = ""
    output: str = ""

    def report(self):
        if self.passed is None:
            return "The developer gave no checks to run."
        result = "passed" if self.passed else "FAILED"
        return f"These checks {result}:\n\n```\n{self.commands}\n```\n\nEnd of their output:\n\n```\n{self.output}\n```"


class Result(NamedTuple):
    summary: str
    patch: Path  # empty if nothing changed
    checks: Checks


def clean(text):
    """Text that is safe to publish: none of the secrets this service holds."""
    for k in SECRETS:
        if ENV.get(k):
            text = text.replace(ENV[k], "[removed]")
    return text


def read(path, limit=None):
    """Read the end of a file a container wrote. Links are refused: one could point at this service's own files."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return ""
    with open(fd, errors="replace") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return ""
        return clean(f.read().strip()[-limit if limit else 0:])


def model_up():
    req = urllib.request.Request(
        ENV.get("MODEL_URL", "http://127.0.0.1:8080/v1") + "/models",
        headers={"Authorization": f"Bearer {ENV['MODEL_API_KEY']}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10):
            return True
    except (OSError, urllib.error.URLError):
        return False


def git(*args, cwd):
    env = {k: v for k, v in ENV.items() if k not in SECRETS}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


def stop():
    """Remove the containers, if any. After a restart, an old one may still be writing to its folder."""
    subprocess.run(["docker", "rm", "-f", CONTAINER, REVIEW_CONTAINER], capture_output=True)


def run(folder, checkout, prompt, attempt, deadline):
    """Work on the checkout's current commit inside folder. The checkout itself is not changed.

    A later attempt carries on in the same work folder. Its patch still covers everything since the checkout.
    """
    out = folder / f"out-{attempt}"
    out.mkdir()
    base_sha = git("rev-parse", "HEAD", cwd=checkout)
    if attempt == 1:
        for d in ("in", "work"):
            (folder / d).mkdir()
        git("bundle", "create", str(folder / "in/repo.bundle"), "HEAD", cwd=checkout)
    elif commands := read(folder / f"out-{attempt - 1}/checks.sh"):
        (out / "checks.sh").write_text(commands + "\n")
    (folder / "in/prompt.md").write_text(prompt)

    cmd = [
        "docker", "run", "--rm", "--name", CONTAINER,
        "--user", f"{os.getuid()}:{os.getgid()}",
        "--network", ENV.get("AGENT_NETWORK", "muse-glimmer_default"),
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", "1024", "--memory", ENV.get("MEMORY", "8g"), "--cpus", ENV.get("CPUS", "4"),
        "-v", f"{folder}/in:/job/in:ro", "-v", f"{out}:/job/out", "-v", f"{folder}/work:/work",
        "-e", "MODEL_API_KEY", "-e", f"BASE_SHA={base_sha}",
        "-e", f"MODEL={ENV.get('MODEL', 'muse-glimmer-1.5')}", "-e", f"THINKING={ENV.get('THINKING', 'high')}",
        IMAGE,
    ]  # fmt: skip
    env = {k: v for k, v in ENV.items() if k not in ("GITHUB_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")}
    try:
        p = subprocess.run(cmd, env=env, timeout=max(0, deadline - time.monotonic()), capture_output=True, text=True,
                           errors="replace")  # fmt: skip
    except subprocess.TimeoutExpired:
        stop()
        raise Failed("I ran out of time, so I stopped without opening a pull request.")
    if p.returncode:
        tail = clean(read(out / "stderr.log") + "\n" + p.stderr).strip()[-1500:]
        raise Failed(f"The run failed, so nothing was pushed.\n\n```\n{tail}\n```")

    patch = folder / f"change-{attempt}.patch"
    if (out / "change.patch").is_symlink():
        raise Failed("The run left an unusable result, so nothing was pushed.")
    shutil.copy(out / "change.patch", patch)
    summary = read(out / "summary.md") or "(The agent left no summary.)"
    status = read(out / "checks.status")
    checks = Checks(status == "0", read(out / "checks.sh", 2000), read(out / "checks.log", 6000)) if status else Checks(None)
    return Result(summary, patch, checks)
