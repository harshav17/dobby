"""Runs one coding job with the local model, in a throwaway container.

It gets a checkout and a prompt, and gives back a summary and a patch. It knows nothing about where
the job came from or where the result goes.
"""
import os
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import NamedTuple

ENV = os.environ
CONTAINER = "issue-agent-job"
IMAGE = ENV.get("IMAGE", "issue-agent-worker")
SECRETS = ("GITHUB_TOKEN", "MODEL_API_KEY")


class Failed(Exception):
    """A failure worth telling the user about."""


class Result(NamedTuple):
    summary: str
    patch: Path  # empty if nothing changed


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
    """Remove the container, if there is one. After a restart, an old one may still be writing to its folder."""
    subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)


def run(folder, checkout, prompt):
    """Work on the checkout's current commit inside folder. The checkout itself is not changed."""
    for d in ("in", "out", "work"):
        (folder / d).mkdir()
    base_sha = git("rev-parse", "HEAD", cwd=checkout)
    git("bundle", "create", str(folder / "in/repo.bundle"), "HEAD", cwd=checkout)
    (folder / "in/prompt.md").write_text(prompt)

    minutes = int(ENV.get("TIMEOUT_MINUTES", "90"))
    cmd = [
        "docker", "run", "--rm", "--name", CONTAINER,
        "--user", f"{os.getuid()}:{os.getgid()}",
        "--network", ENV.get("AGENT_NETWORK", "muse-glimmer_default"),
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", "1024", "--memory", ENV.get("MEMORY", "8g"), "--cpus", ENV.get("CPUS", "4"),
        "-v", f"{folder}/in:/job/in:ro", "-v", f"{folder}/out:/job/out", "-v", f"{folder}/work:/work",
        "-e", "MODEL_API_KEY", "-e", f"BASE_SHA={base_sha}",
        "-e", f"MODEL={ENV.get('MODEL', 'muse-glimmer-1.5')}", "-e", f"THINKING={ENV.get('THINKING', 'high')}",
        IMAGE,
    ]  # fmt: skip
    env = {k: v for k, v in ENV.items() if k != "GITHUB_TOKEN"}
    try:
        p = subprocess.run(cmd, env=env, timeout=minutes * 60, capture_output=True, text=True, errors="replace")
    except subprocess.TimeoutExpired:
        stop()
        raise Failed(f"I ran out of time after {minutes} minutes, so I stopped without opening a pull request.")
    if p.returncode:
        errors = folder / "out/stderr.log"
        tail = (errors.read_text(errors="replace") if errors.exists() else "") + p.stderr
        raise Failed(f"The run failed, so nothing was pushed.\n\n```\n{tail.strip()[-1500:]}\n```")

    summary = (folder / "out/summary.md").read_text(errors="replace").strip() or "(The agent left no summary.)"
    return Result(summary, folder / "out/change.patch")
