#!/usr/bin/env python3
"""Dobby: takes jobs from his sources, one at a time, and works on them with the local model.

A source has next_job() and reset(). A job has start(), prepare(folder), deliver(result) and fail(text).
See "Where new things plug in" in server/README.md.
"""
import os
import shutil
import sys
import time
from pathlib import Path

import loop
import runner
from github import GitHubIssues
from log import log

ENV = os.environ
FOLDER = Path(ENV.get("STATE_DIR", "/var/lib/issue-agent")) / "job"


def work(job):
    log(f"{job}: starting")
    try:
        job.start()
        runner.stop()
        shutil.rmtree(FOLDER, ignore_errors=True)
        FOLDER.mkdir(parents=True)
        checkout, task = job.prepare(FOLDER)
        job.deliver(loop.run(str(job), FOLDER, checkout, task))
    except Exception as e:  # report it and move on to the next job
        log(f"{job}: {type(e).__name__}: {e}")
        known = isinstance(e, runner.Failed)
        job.fail(str(e) if known else "Something went wrong on the server. The details are in its log.")


def tick(sources):
    """Work on at most one job. Returns True if there was one."""
    job = next((j for s in sources if (j := s.next_job())), None)
    if not job:
        return False
    if not runner.model_up():
        log("the model server is not answering; waiting")
        return False
    work(job)
    return True


def main():
    missing = [k for k in ("GITHUB_TOKEN", "ALLOWED_USERS", "MODEL_API_KEY") if not ENV.get(k)]
    if missing:
        sys.exit("Missing settings: " + ", ".join(missing))
    sources = [GitHubIssues()]
    while True:
        busy = False
        try:
            busy = tick(sources)
        except (RuntimeError, OSError) as e:  # a source is unreachable; try again later
            log(str(e))
            for s in sources:
                s.reset()
        if "--once" in sys.argv:
            return
        if not busy:
            time.sleep(int(ENV.get("POLL_SECONDS", "60")))


if __name__ == "__main__":
    main()
