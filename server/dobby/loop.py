"""The developer and reviewer loop: the local model writes a change, Claude reviews it, and it goes again if needed.

Both follow a page of instructions in skills/. Every review is saved, so those pages can be improved from what
actually went wrong.
"""
import json
import os
import time
from pathlib import Path
from typing import NamedTuple

import reviewer
import runner
from log import log

ENV = os.environ
SKILL = Path(__file__).parent / "skills/developer.md"
SAVED = Path(ENV.get("STATE_DIR", "/var/lib/issue-agent")) / "reviews.jsonl"


class Work(NamedTuple):
    summary: str
    patch: Path  # empty if nothing changed
    verdict: str = ""  # how the review ended, for the pull request


def developer_prompt(task, last, comments):
    parts = [SKILL.read_text().strip(), task]
    if last:
        parts.append(
            "# Your last attempt was sent back\n\nYour change is still in the current directory. Continue from it.\n\n"
            f"## Checks\n\n{last.checks.report()}\n\n## Review\n\n{comments or '(no review this time)'}"
        )
    return "\n\n".join(parts)


def save(name, attempt, result, review, problem):
    record = {
        "time": time.strftime("%FT%T%z"), "job": name, "attempt": attempt,
        "checks_passed": result.checks.passed, "approved": review and review.approved,
        "review": review and review.text, "no_review_because": problem,
        "summary": result.summary, "patch": runner.read(result.patch, 100_000),
    }  # fmt: skip
    with SAVED.open("a") as f:
        f.write(json.dumps(record) + "\n")


def verdict(attempts, checks, review, problem):
    tries = "1 attempt" if attempts == 1 else f"{attempts} attempts"
    ran = {True: "The checks passed.", False: "**The checks failed.**", None: "There were no checks to run."}
    tail = "" if checks.passed is not False else f"\n\n{checks.report()}"
    if problem:
        return f"**Not reviewed.** {problem}. {ran[checks.passed]}{tail}"
    if review.approved and checks.passed is not False:
        return f"**Approved by Claude after {tries}.** {ran[checks.passed]}\n\n{review.text}"
    return f"**Still not approved after {tries}.** {ran[checks.passed]}{tail}\n\nClaude's last review:\n\n{review.text}"


def run(name, folder, checkout, task):
    """Work on the task until the checks pass and the review approves, or the attempts or the time run out."""
    limit = int(ENV.get("ATTEMPTS", "3"))
    deadline = time.monotonic() + int(ENV.get("TIMEOUT_MINUTES", "90")) * 60
    last, comments, ending = None, "", ""
    for attempt in range(1, limit + 1):
        log(f"{name}: attempt {attempt} of {limit}")
        try:
            result = runner.run(folder, checkout, developer_prompt(task, last, comments), attempt, deadline)
        except runner.Failed as e:
            if not last:
                raise
            log(f"{name}: attempt {attempt} did not finish: {e}")
            return Work(last.summary, last.patch, f"{ending}\n\nI tried again after this, but didn't finish.")
        if not result.patch.stat().st_size:
            return Work(result.summary, result.patch)

        review = problem = None
        try:
            review = reviewer.review(folder, checkout, task, result, comments)
        except reviewer.Unavailable as e:
            problem = str(e)
        save(name, attempt, result, review, problem)
        ending = verdict(attempt, result.checks, review, problem)
        log(f"{name}: checks passed: {result.checks.passed}, approved: {review.approved if review else problem}")
        last, comments = result, review.text if review else ""
        if result.checks.passed is not False and (problem or review.approved):
            break
    return Work(last.summary, last.patch, ending)
