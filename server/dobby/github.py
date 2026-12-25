"""Work from GitHub issues. Finds queued issues, and turns results into draft pull requests.

Dobby's name (AGENT_NAME) is both the topic that marks a repo and the label that queues an issue.
The GitHub token is used only in this file and never reaches the worker container.
"""
import base64
import json
import os
import subprocess
import urllib.error
import urllib.parse
import urllib.request

import runner
from log import log

ENV = os.environ
API = ENV.get("GITHUB_API", "https://api.github.com")
GIT_HOST = ENV.get("GITHUB_GIT", "https://github.com")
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


def gh(method, path, body=None):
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
    env = {k: v for k, v in ENV.items() if k not in runner.SECRETS}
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
    gh("POST", f"/repos/{repo}/issues/{number}/comments", {
        "body": f"{text[:MAX_TEXT]}\n\n_{DISPLAY}, on the home server_\n\n{MARK}",
    })  # fmt: skip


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


class IssueJob:
    """One queued issue, from the label to the pull request."""

    def __init__(self, repo, issue):
        self.repo, self.issue, self.number = repo, issue, issue["number"]
        self.pull = None

    def __str__(self):
        return f"{self.repo}#{self.number}"

    def start(self):
        set_label(self.repo, self.number, WORKING)

    def prepare(self, folder):
        """Clone the repo into folder and return the checkout and the prompt."""
        repo, number, owner = self.repo, self.number, self.repo.split("/")[0]
        self.default = gh("GET", f"/repos/{repo}")["default_branch"]
        self.clone = clone = folder / "clone"
        git("clone", "-q", f"{GIT_HOST}/{repo}.git", str(clone))

        # Carry on from an open pull request for this issue; otherwise start fresh.
        self.branch, k = f"{NAME}/issue-{number}", 1
        while git("branch", "-r", "--list", f"origin/{self.branch}", cwd=clone):
            head = urllib.parse.quote(f"{owner}:{self.branch}")
            found = gh("GET", f"/repos/{repo}/pulls?state=open&head={head}")
            if found:
                self.pull = found[0]
                break
            k += 1
            self.branch = f"{NAME}/issue-{number}-{k}"
        start = self.branch if self.pull else self.default
        git("checkout", "-q", "-B", self.branch, f"origin/{start}", cwd=clone)
        return clone, write_prompt(self.issue, notes(repo, number, self.pull), self.pull)

    def deliver(self, result):
        repo, number, title = self.repo, self.number, self.issue["title"]
        if not result.patch.stat().st_size:
            comment(repo, number, f"I made no code changes.\n\n{result.summary}")
            set_label(repo, number, STUCK if self.pull else DONE)
            log(f"{self}: no changes")
            return

        # The container's own .git is never used here: only the patch crosses over.
        git("apply", "--index", "--binary", str(result.patch), cwd=self.clone)
        git(
            "-c", f"user.name={DISPLAY}", "-c", f"user.email={NAME}@localhost",
            "commit", "-q", "-m", f"{title}\n\nRefs #{number}", cwd=self.clone,
        )  # fmt: skip
        try:
            git("push", "-q", "origin", f"HEAD:refs/heads/{self.branch}", cwd=self.clone)
        except RuntimeError as e:
            raise runner.Failed(
                f"I finished the change but GitHub refused the push.\n\n```\n{e}\n```\n\n{result.summary}"
            )

        if self.pull:
            comment(repo, self.pull["number"], f"Updated.\n\n{result.summary}")
        else:
            self.pull = gh("POST", f"/repos/{repo}/pulls", {
                "title": title, "head": self.branch, "base": self.default, "draft": True,
                "body": f"Closes #{number}\n\n{result.summary[:MAX_TEXT]}\n\n"
                        f"_Written by {DISPLAY}, the local model on the home server. Nobody has reviewed it yet._"
                        f"\n\n{MARK}",
            })  # fmt: skip
            comment(repo, number, f"Draft pull request: #{self.pull['number']}")
        set_label(repo, number, DONE)
        log(f"{self}: pull request #{self.pull['number']}")

    def fail(self, text):
        comment(self.repo, self.number, text)
        set_label(self.repo, self.number, STUCK)


def tagged_repos():
    """Repos the token's owner owns that carry the topic, looked up each time so tagging is enough."""
    found = gh_list("/user/repos?affiliation=owner&sort=full_name")
    return [r["full_name"] for r in found if NAME in (r.get("topics") or []) and not r.get("archived")]


def prepare(repo):
    have = {l["name"] for l in gh_list(f"/repos/{repo}/labels")}
    for name, (color, description) in LABELS.items():
        if name not in have:
            gh("POST", f"/repos/{repo}/labels", {"name": name, "color": color, "description": description})
    # Only one copy of this service runs, so anything still marked working was cut off by a restart.
    for i in gh_list(f"/repos/{repo}/issues?state=open&labels={WORKING}"):
        log(f"{repo}#{i['number']}: was interrupted, queueing again")
        set_label(repo, i["number"], QUEUE)


class GitHubIssues:
    """The source of jobs: issues with Dobby's label, in repos with Dobby's topic."""

    def __init__(self):
        self.ready, self.broken = set(), {}
        log(f"looking for repos with the topic {NAME}")

    def reset(self):
        """Set every repo up again next time, which also requeues anything that was cut off."""
        self.ready.clear()

    def next_job(self):
        """The oldest queued issue across all tagged repos, or None."""
        self.watch()
        queued = []
        for repo in sorted(self.ready):
            for i in gh_list(f"/repos/{repo}/issues?state=open&labels={QUEUE}"):
                if "pull_request" in i:
                    continue
                if allowed(i["user"]):
                    queued.append((i["created_at"], repo, i))
                    continue
                log(f"{repo}#{i['number']}: refused, {i['user']['login']} is not in ALLOWED_USERS")
                comment(repo, i["number"], "I only take issues you wrote yourself. Copy the parts you want into a "
                                           "new issue and label that one.")  # fmt: skip
                set_label(repo, i["number"], STUCK)
        return IssueJob(*min(queued, key=lambda q: q[0])[1:]) if queued else None

    def watch(self):
        """Follow the topic: set up newly tagged repos, drop untagged ones. One bad repo never blocks the rest."""
        repos = tagged_repos()
        for repo in repos:
            if repo in self.ready:
                continue
            try:
                prepare(repo)
            except RuntimeError as e:
                if self.broken.get(repo) != str(e):
                    log(f"{repo}: tagged, but I can't use it. Check that Issues are on and the token covers it. {e}")
                    self.broken[repo] = str(e)
                continue
            self.broken.pop(repo, None)
            self.ready.add(repo)
            log(f"watching {repo}")
        for repo in self.ready - set(repos):
            self.ready.discard(repo)
            log(f"no longer watching {repo}")
