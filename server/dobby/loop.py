"""The developer and reviewer loop: the local model writes a change, Claude reviews it, and it goes again if needed.

Both follow a page of instructions in skills/. Every review is saved, so those pages can be improved from what
actually went wrong. Each job also leaves one line on how close the model got and how many rounds it took; progress.py
adds those up.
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
STATE = Path(ENV.get("STATE_DIR", "/var/lib/issue-agent"))
REVIEWS, RESULTS = STATE / "reviews.jsonl", STATE / "results.jsonl"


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


def append(path, record):
    with path.open("a") as f:
        f.write(json.dumps(record) + "\n")


def save_review(name, attempt, result, review, problem):
    append(REVIEWS, {
        "time": time.strftime("%FT%T%z"), "job": name, "attempt": attempt,
        "checks_passed": result.checks.passed, "approved": review and review.approved,
        "review": review and review.text, "no_review_because": problem,
        "closeness": review and review.closeness, "gap": review and review.gap,
        "summary": result.summary, "patch": runner.read(result.patch, 100_000),
    })  # fmt: skip


def save_result(name, approved, ratings):
    """One line for the whole job. The models and version say what to compare when the numbers move."""
    version = Path(__file__).parent / "VERSION"
    append(RESULTS, {
        "time": time.strftime("%FT%T%z"), "job": name, "approved": approved, "rounds": len(ratings),
        "closeness": ratings, "developer": ENV.get("MODEL"), "reviewer": ENV.get("REVIEW_MODEL"),
        "version": version.read_text().strip() if version.exists() else None,
    })  # fmt: skip


def verdict(ratings, checks, review, problem):
    tries = "1 attempt" if len(ratings) == 1 else f"{len(ratings)} attempts"
    close = "Closeness to a real solution: " + ", then ".join(f"{r}/5" if r else "not rated" for r in ratings) + "."
    ran = {True: "The checks passed.", False: "**The checks failed.**", None: "There were no checks to run."}
    tail = "" if checks.passed is not False else f"\n\n{checks.report()}"
    if problem:
        return f"**Not reviewed.** {problem}. {ran[checks.passed]}{tail}"
    if review.approved and checks.passed is not False:
        return f"**Approved by Claude after {tries}.** {ran[checks.passed]} {close}\n\n{review.text}"
    return f"**Still not approved after {tries}.** {ran[checks.passed]} {close}{tail}\n\nClaude's last review:\n\n{review.text}"


def run(name, folder, checkout, task):
    """Work on the task until the checks pass and the review approves, or the attempts or the time run out."""
    limit = int(ENV.get("ATTEMPTS", "3"))
    deadline = time.monotonic() + int(ENV.get("TIMEOUT_MINUTES", "90")) * 60
    last, comments, ending, approved, ratings = None, "", "", False, []
    for attempt in range(1, limit + 1):
        log(f"{name}: attempt {attempt} of {limit}")
        try:
            result = runner.run(folder, checkout, developer_prompt(task, last, comments), attempt, deadline)
        except runner.Failed as e:
            if not last:
                raise
            log(f"{name}: attempt {attempt} did not finish: {e}")
            ending += "\n\nI tried again after this, but didn't finish."
            break
        if not result.patch.stat().st_size:
            return Work(result.summary, result.patch)

        review = problem = None
        try:
            review = reviewer.review(folder, checkout, task, result, comments)
        except reviewer.Unavailable as e:
            problem = str(e)
        save_review(name, attempt, result, review, problem)
        ratings.append(review and review.closeness)
        ending = verdict(ratings, result.checks, review, problem)
        log(f"{name}: checks passed: {result.checks.passed}, approved: {review.approved if review else problem}")
        last, comments = result, review.text if review else ""
        if result.checks.passed is not False and (problem or review.approved):
            approved = bool(review)
            break
    if any(ratings):
        save_result(name, approved, ratings)
    return Work(last.summary, last.patch, ending)
