#!/usr/bin/env python3
"""Works GitHub issues with a local model and opens draft pull requests.

Its name (AGENT_NAME) is both the GitHub topic that marks a repo and the label that queues an issue.

Runs on the home server and only makes outbound requests, so no port needs opening.
The GitHub token stays in this process. The coding agent runs in a throwaway container
that gets a copy of the repo and gives back a patch.
"""
import base64
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ENV = os.environ
API = ENV.get("GITHUB_API", "https://api.github.com")
GIT_HOST = ENV.get("GITHUB_GIT", "https://github.com")
STATE = Path(ENV.get("STATE_DIR", "/var/lib/issue-agent"))
CONTAINER = "issue-agent-job"
IMAGE = ENV.get("IMAGE", "issue-agent-worker")
NAME = ENV.get("AGENT_NAME", "dobby")
DISPLAY = NAME.capitalize()
QUEUE, WORKING, DONE, STUCK = NAME, f"{NAME}-working", f"{NAME}-done", f"{NAME}-stuck"
LABELS = {
    QUEUE: ("1d76db", f"Queued for {DISPLAY}"),
    WORKING: ("fbca04", f"{DISPLAY} is on it"),
    DONE: ("0e8a16", f"{DISPLAY} finished; review its work"),
    STUCK: ("d93f0b", f"{DISPLAY} needs your help"),
}
MARK = "<!-- issue-agent -->"
MAX_TEXT = 60_000


class Failed(Exception):
    """A failure worth telling the user about on the issue."""


def log(msg):
    print(time.strftime("%F %T"), msg, flush=True)


def gh(method, path, body=None, ok_missing=False):
    req = urllib.request.Request(
        API + path,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {ENV['GITHUB_TOKEN']}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "issue-agent",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read()
            return json.loads(data) if data else None
    except urllib.error.HTTPError as e:
        if ok_missing and e.code == 404:
            return None
        detail = e.read().decode(errors="replace")[:400]
        raise RuntimeError(f"GitHub {method} {path}: {e.code} {detail}") from None


def gh_list(path):
    out, page, sep = [], 1, "&" if "?" in path else "?"
    while True:
        batch = gh("GET", f"{path}{sep}per_page=100&page={page}")
        out += batch
        if len(batch) < 100:
            return out
        page += 1


def git(*args, cwd=None):
    """Run git with the token passed through the environment, so it never lands on disk."""
    env = {k: v for k, v in ENV.items() if k not in ("GITHUB_TOKEN", "MODEL_API_KEY")}
    basic = base64.b64encode(f"x-access-token:{ENV['GITHUB_TOKEN']}".encode()).decode()
    env.update(
        GIT_TERMINAL_PROMPT="0",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_CONFIG_COUNT="2",
        GIT_CONFIG_KEY_0=f"http.{GIT_HOST}/.extraHeader",
        GIT_CONFIG_VALUE_0=f"Authorization: Basic {basic}",
        GIT_CONFIG_KEY_1="core.hooksPath",
        GIT_CONFIG_VALUE_1="/dev/null",
    )
    p = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, errors="replace")
    if p.returncode:
        raise RuntimeError(f"git {args[0]}: {p.stderr.strip()[-600:]}")
    return p.stdout.strip()


def allowed(user):
    names = {u.strip().lower() for u in ENV["ALLOWED_USERS"].split(",") if u.strip()}
    return bool(user) and user["login"].lower() in names


def set_label(repo, number, new):
    issue = gh("GET", f"/repos/{repo}/issues/{number}")
    keep = [l["name"] for l in issue["labels"] if l["name"] not in LABELS]
    gh("PUT", f"/repos/{repo}/issues/{number}/labels", {"labels": keep + [new]})


def comment(repo, number, text):
    gh("POST", f"/repos/{repo}/issues/{number}/comments", {"body": f"{text[:MAX_TEXT]}\n\n_{DISPLAY}, on the home server_\n\n{MARK}"})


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


def notes(repo, number, pull):
    """What the allowed users said on the issue and its pull request, oldest first."""
    items = gh_list(f"/repos/{repo}/issues/{number}/comments")
    if pull:
        n = pull["number"]
        items += gh_list(f"/repos/{repo}/issues/{n}/comments")
        items += gh_list(f"/repos/{repo}/pulls/{n}/comments")
        for r in gh_list(f"/repos/{repo}/pulls/{n}/reviews"):
            items.append({**r, "created_at": r.get("submitted_at") or ""})
    out = []
    for c in sorted(items, key=lambda c: c["created_at"]):
        if c.get("body") and MARK not in c["body"] and allowed(c["user"]):
            where = f" on {c['path']}:{c.get('line') or '?'}" if c.get("path") else ""
            out.append(f"[{c['created_at']}{where}] {c['body']}")
    return out


def write_prompt(issue, said, pull):
    parts = [
        "You are working alone on the repository in the current directory. Nobody can answer questions while you work.",
        f"# Issue #{issue['number']}: {issue['title']}",
        issue.get("body") or "(no description)",
    ]
    if said:
        parts.append("# Follow-up comments, oldest first\n\n" + "\n\n".join(said))
    if pull:
        parts.append(
            "Your earlier work on this issue is already in the repository. Address the newest comments, and keep "
            "the parts nobody objected to."
        )
    parts.append(
        "# How to work\n\n"
        "- Read the project's own instructions first (README, AGENTS.md, CONTRIBUTING).\n"
        "- Make the smallest change that fully resolves the issue, in the style of the surrounding code.\n"
        "- Find and run the project's tests and linters. Never weaken or delete a test to make it pass.\n"
        "- Leave your changes in the working tree. Do not push, and remove any scratch files.\n"
        "- If the issue only asks a question, answer it and change nothing.\n"
        "- If the issue is too unclear to act on, change nothing and say exactly what you need to know.\n"
        "- Finish with a short summary: what you changed, which checks you ran and their real results, "
        "and anything left undone."
    )
    return "\n\n".join(parts)


def run_worker(job, base_sha):
    minutes = int(ENV.get("TIMEOUT_MINUTES", "90"))
    cmd = [
        "docker", "run", "--rm", "--name", CONTAINER,
        "--user", f"{os.getuid()}:{os.getgid()}",
        "--network", ENV.get("AGENT_NETWORK", "muse-glimmer_default"),
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--pids-limit", "1024", "--memory", ENV.get("MEMORY", "8g"), "--cpus", ENV.get("CPUS", "4"),
        "-v", f"{job}/in:/job/in:ro", "-v", f"{job}/out:/job/out", "-v", f"{job}/work:/work",
        "-e", "MODEL_API_KEY", "-e", f"BASE_SHA={base_sha}",
        "-e", f"MODEL={ENV.get('MODEL', 'muse-glimmer-1.5')}", "-e", f"THINKING={ENV.get('THINKING', 'high')}",
        IMAGE,
    ]  # fmt: skip
    env = {k: v for k, v in ENV.items() if k != "GITHUB_TOKEN"}
    try:
        p = subprocess.run(cmd, env=env, timeout=minutes * 60, capture_output=True, text=True, errors="replace")
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)
        raise Failed(f"I ran out of time after {minutes} minutes, so I stopped without opening a pull request.")
    if p.returncode:
        errors = job / "out/stderr.log"
        tail = (errors.read_text(errors="replace") if errors.exists() else "") + p.stderr
        raise Failed(f"The run failed, so nothing was pushed.\n\n```\n{tail.strip()[-1500:]}\n```")


def work(repo, issue):
    number = issue["number"]
    owner = repo.split("/")[0]
    log(f"{repo}#{number}: starting: {issue['title']}")
    set_label(repo, number, WORKING)

    subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)  # left over from a restart
    job = STATE / "job"
    shutil.rmtree(job, ignore_errors=True)
    for d in ("in", "out", "work"):
        (job / d).mkdir(parents=True)

    default = gh("GET", f"/repos/{repo}")["default_branch"]
    clone = job / "clone"
    git("clone", "-q", f"{GIT_HOST}/{repo}.git", str(clone))

    # Carry on from an open pull request for this issue; otherwise start fresh.
    branch, pull, k = f"{NAME}/issue-{number}", None, 1
    while git("branch", "-r", "--list", f"origin/{branch}", cwd=clone):
        head = urllib.parse.quote(f"{owner}:{branch}")
        found = gh("GET", f"/repos/{repo}/pulls?state=open&head={head}")
        if found:
            pull = found[0]
            break
        k += 1
        branch = f"{NAME}/issue-{number}-{k}"
    git("checkout", "-q", "-B", branch, f"origin/{branch if pull else default}", cwd=clone)
    base_sha = git("rev-parse", "HEAD", cwd=clone)

    git("bundle", "create", str(job / "in/repo.bundle"), "HEAD", branch, cwd=clone)
    (job / "in/prompt.md").write_text(write_prompt(issue, notes(repo, number, pull), pull))
    run_worker(job, base_sha)

    summary = (job / "out/summary.md").read_text(errors="replace").strip() or "(The agent left no summary.)"
    patch = job / "out/change.patch"
    if not patch.stat().st_size:
        comment(repo, number, f"I made no code changes.\n\n{summary}")
        set_label(repo, number, STUCK if pull else DONE)
        log(f"{repo}#{number}: no changes")
        return

    # The container's own .git is never used here: only the patch crosses over.
    git("apply", "--index", "--binary", str(patch), cwd=clone)
    git(
        "-c", f"user.name={DISPLAY}", "-c", f"user.email={NAME}@localhost",
        "commit", "-q", "-m", f"{issue['title']}\n\nRefs #{number}", cwd=clone,
    )  # fmt: skip
    try:
        git("push", "-q", "origin", f"HEAD:refs/heads/{branch}", cwd=clone)
    except RuntimeError as e:
        raise Failed(f"I finished the change but GitHub refused the push.\n\n```\n{e}\n```\n\n{summary}")

    if pull:
        comment(repo, pull["number"], f"Updated.\n\n{summary}")
    else:
        pull = gh("POST", f"/repos/{repo}/pulls", {
            "title": issue["title"], "head": branch, "base": default, "draft": True,
            "body": f"Closes #{number}\n\n{summary[:MAX_TEXT]}\n\n"
                    f"_Written by {DISPLAY}, the local model on the home server. Nobody has reviewed it yet._\n\n{MARK}",
        })  # fmt: skip
        comment(repo, number, f"Draft pull request: #{pull['number']}")
    set_label(repo, number, DONE)
    log(f"{repo}#{number}: pull request #{pull['number']}")


def tagged_repos():
    """Repos the token's owner owns that carry the topic, looked up each time so tagging is enough."""
    found = gh_list("/user/repos?affiliation=owner&sort=full_name")
    return [r["full_name"] for r in found if NAME in (r.get("topics") or []) and not r.get("archived")]


def next_issue(repos):
    """The oldest queued issue across all repos."""
    queued = []
    for repo in repos:
        for i in gh_list(f"/repos/{repo}/issues?state=open&labels={QUEUE}"):
            if "pull_request" in i:
                continue
            if allowed(i["user"]):
                queued.append((i["created_at"], repo, i))
            else:
                log(f"{repo}#{i['number']}: refused, {i['user']['login']} is not in ALLOWED_USERS")
                comment(repo, i["number"], "I only take issues you wrote yourself. Copy the parts you want into a "
                                           "new issue and label that one.")  # fmt: skip
                set_label(repo, i["number"], STUCK)
    return min(queued, key=lambda q: q[0])[1:] if queued else None


def prepare(repo):
    have = {l["name"] for l in gh_list(f"/repos/{repo}/labels")}
    for name, (color, description) in LABELS.items():
        if name not in have:
            gh("POST", f"/repos/{repo}/labels", {"name": name, "color": color, "description": description})
    # Only one copy of this service runs, so anything still marked working was cut off by a restart.
    for i in gh_list(f"/repos/{repo}/issues?state=open&labels={WORKING}"):
        log(f"{repo}#{i['number']}: was interrupted, queueing again")
        set_label(repo, i["number"], QUEUE)


def watch(ready, broken):
    """Follow the topic: set up newly tagged repos and drop untagged ones. One bad repo never blocks the rest."""
    repos = tagged_repos()
    for repo in repos:
        if repo in ready:
            continue
        try:
            prepare(repo)
        except RuntimeError as e:
            if broken.get(repo) != str(e):
                log(f"{repo}: tagged, but I can't use it. Check that Issues are on and the token covers it. {e}")
                broken[repo] = str(e)
            continue
        broken.pop(repo, None)
        ready.add(repo)
        log(f"watching {repo}")
    for repo in ready - set(repos):
        ready.discard(repo)
        log(f"no longer watching {repo}")


def tick(repos):
    """Work at most one issue. Returns True if there was one."""
    found = next_issue(repos)
    if not found:
        return False
    if not model_up():
        log("the model server is not answering; waiting")
        return False
    repo, issue = found
    try:
        work(repo, issue)
    except Exception as e:  # report it and move on to the next issue
        log(f"{repo}#{issue['number']}: {type(e).__name__}: {e}")
        text = str(e) if isinstance(e, Failed) else "Something went wrong on the server. The details are in its log."
        comment(repo, issue["number"], text)
        set_label(repo, issue["number"], STUCK)
    return True


def main():
    missing = [k for k in ("GITHUB_TOKEN", "ALLOWED_USERS", "MODEL_API_KEY") if not ENV.get(k)]
    if missing:
        sys.exit("Missing settings: " + ", ".join(missing))
    log(f"looking for repos with the topic {NAME}")
    ready, broken = set(), {}
    while True:
        busy = False
        try:
            watch(ready, broken)
            busy = tick(sorted(ready))
        except (RuntimeError, OSError) as e:  # GitHub unreachable; requeue anything cut off, then carry on
            log(str(e))
            ready.clear()
        if "--once" in sys.argv:
            return
        if not busy:
            time.sleep(int(ENV.get("POLL_SECONDS", "60")))


if __name__ == "__main__":
    main()
