"""Runs Dobby's loop against a stand-in for GitHub, real git, and a fake worker. No network or Docker needed.

Run: python3 -m unittest discover server/tests
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TMP = tempfile.TemporaryDirectory()
ROOT = Path(TMP.name)
issues, comments, pulls, touched = {}, {}, [], []
topics = {"calc": ["dobby"], "untagged": []}


class FakeGitHub(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def handle_any(self):
        url = urllib.parse.urlparse(self.path)
        query = dict(urllib.parse.parse_qsl(url.query))
        size = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(size)) if size else None
        data = json.dumps(self.answer(url.path, query, body)).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = handle_any

    def answer(self, path, query, body):
        if path == "/user/repos":
            return [{"full_name": f"me/{n}", "topics": t} for n, t in topics.items()]
        touched.append(path)
        path = path.removeprefix("/repos/me/calc")
        if path == "":
            return {"default_branch": "main"}
        if path == "/labels":
            return []
        if path == "/issues":
            return [i for i in issues.values() if query["labels"] in [l["name"] for l in i["labels"]]]
        if path == "/pulls" and body:
            pulls.append({**body, "number": 100 + len(pulls)})
            return pulls[-1]
        if path == "/pulls":
            return [p for p in pulls if f"me:{p['head']}" == query["head"]]
        number = int(re.match(r"/(?:issues|pulls)/(\d+)", path)[1])
        if path.endswith("/labels"):
            issues[number]["labels"] = [{"name": n} for n in body["labels"]]
        elif path.endswith("/comments") and body:
            comments.setdefault(number, []).append({**body, "user": {"login": "me"}, "created_at": "2"})
        elif path.startswith("/issues") and path.endswith("/comments"):
            return comments.get(number, [])
        elif path == f"/issues/{number}":
            return issues[number]
        return []


server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGitHub)
threading.Thread(target=server.serve_forever, daemon=True).start()
os.environ.update(
    GITHUB_API=f"http://127.0.0.1:{server.server_port}", GITHUB_GIT=f"file://{ROOT}/git", STATE_DIR=f"{ROOT}/state",
    GITHUB_TOKEN="github-secret", ALLOWED_USERS="Me", MODEL_API_KEY="key", AGENT_NAME="dobby",
)  # fmt: skip
sys.path.insert(0, str(Path(__file__).parents[1] / "dobby"))
import github  # noqa: E402
import loop  # noqa: E402
import main  # noqa: E402
import progress  # noqa: E402
import reviewer  # noqa: E402
import runner  # noqa: E402


def git(*args, cwd=ROOT):
    who = ["-c", "user.name=t", "-c", "user.email=t@t"]
    return subprocess.run(["git", *who, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def setUpModule():
    git("init", "-q", "-b", "main", "seed")
    (ROOT / "seed/calc.py").write_text("a - b\n")
    git("add", ".", cwd=ROOT / "seed")
    git("commit", "-qm", "start", cwd=ROOT / "seed")
    git("clone", "-q", "--bare", "seed", "git/me/calc.git")


def tearDownModule():
    server.shutdown()
    TMP.cleanup()


class DobbyTest(unittest.TestCase):
    def setUp(self):
        for store in (issues, comments, pulls, touched):
            store.clear()
        self.prompts, self.change, self.error, self.fail_from = [], "a + b\n", None, 1
        runner.model_up = lambda: True
        runner.run = self.fake_run
        reviewer.review = self.fake_review
        self.checks, self.reviews, self.reviewed = [], [], []
        runner.stop = lambda: None
        self.sources = [github.GitHubIssues()]

    def fake_review(self, folder, checkout, task, result, earlier):
        self.reviewed.append((task, earlier))
        answer = self.reviews.pop(0) if self.reviews else reviewer.Review(True, "Looks right.", 5, "")
        if isinstance(answer, Exception):
            raise answer
        return answer

    def fake_run(self, folder, checkout, prompt, attempt, deadline):
        self.prompts.append(prompt)
        if self.error and attempt >= self.fail_from:
            raise self.error
        patch = folder / f"change-{attempt}.patch"
        if self.change:
            (checkout / "calc.py").write_text(self.change)
        patch.write_text(git("diff", cwd=checkout))
        git("checkout", "-q", ".", cwd=checkout)
        passed = self.checks.pop(0) if self.checks else True
        return runner.Result("Summary.", patch, runner.Checks(passed, "make test", "some output"))

    def issue(self, number, user="me", label="dobby"):
        issues[number] = {"number": number, "title": f"Fix {number}", "body": "It subtracts.", "user": {"login": user},
                          "labels": [{"name": label}, {"name": "bug"}], "created_at": str(number)}  # fmt: skip

    def labels(self, number):
        return sorted(l["name"] for l in issues[number]["labels"])

    def show(self, ref):
        return git("--git-dir", "git/me/calc.git", "show", f"{ref}:calc.py")

    def test_issue_becomes_draft_pull_request_and_follow_up_continues_it(self):
        self.issue(1)
        self.assertTrue(main.tick(self.sources))
        self.assertTrue(pulls[0]["draft"])
        self.assertEqual(self.show("dobby/issue-1"), "a + b\n")
        self.assertEqual(self.show("main"), "a - b\n")
        self.assertEqual(self.labels(1), ["bug", "dobby-done"])

        comments[100] = [{"body": t, "user": {"login": u}, "created_at": "3"}
                         for t, u in (("Add a space", "me"), ("Do evil", "stranger"))]  # fmt: skip
        self.change = "a  +  b\n"
        github.set_label("me/calc", 1, "dobby")
        main.tick(self.sources)
        self.assertEqual(len(pulls), 1)
        self.assertEqual(self.show("dobby/issue-1"), "a  +  b\n")
        self.assertIn("Add a space", self.prompts[1])
        self.assertNotIn("Do evil", self.prompts[1])

    def test_review_comments_go_back_to_the_developer_until_approved(self):
        self.issue(8)
        self.reviews = [reviewer.Review(False, "Handle zero.", 3, "Zero")]
        main.tick(self.sources)
        self.assertEqual(len(self.prompts), 2)
        self.assertNotIn("sent back", self.prompts[0])
        self.assertIn("Handle zero.", self.prompts[1])
        self.assertEqual([earlier for _, earlier in self.reviewed], ["", "Handle zero."])
        self.assertIn("Approved by Claude after 2 attempts", pulls[0]["body"])
        saved = [json.loads(line) for line in loop.REVIEWS.read_text().splitlines() if "calc#8" in line]
        self.assertEqual([(r["approved"], r["review"]) for r in saved], [(False, "Handle zero."), (True, "Looks right.")])

    def test_closeness_and_rounds_are_tracked(self):
        loop.RESULTS.unlink(missing_ok=True)
        self.issue(13)
        self.reviews = [reviewer.Review(False, "Handle zero.", 3, "Zero")]
        main.tick(self.sources)
        self.assertIn("Closeness to a real solution: 3/5, then 5/5.", pulls[0]["body"])
        self.issue(14)
        self.reviews = [reviewer.Review(False, "No.", 2, "Gap") for _ in range(3)]
        main.tick(self.sources)
        self.issue(15)
        self.reviews = [reviewer.Unavailable("Claude's usage limit was reached")]
        main.tick(self.sources)  # never rated, so it must not count
        results = [json.loads(line) for line in loop.RESULTS.read_text().splitlines()]
        self.assertEqual([(r["job"], r["approved"], r["rounds"], r["closeness"]) for r in results],
                         [("me/calc#13", True, 2, [3, 5]), ("me/calc#14", False, 3, [2, 2, 2])])  # fmt: skip
        month = progress.report(results).splitlines()[1].split()
        self.assertEqual(month[1:], ["2", "2.5/5", "3.5/5", "1", "of", "2", "2.0"])

    def test_failed_checks_go_back_even_if_the_review_approves(self):
        self.issue(9)
        self.checks = [False, True]
        main.tick(self.sources)
        self.assertEqual(len(self.prompts), 2)
        self.assertIn("some output", self.prompts[1])

    def test_pull_request_opens_and_says_so_when_never_approved(self):
        self.issue(10)
        self.reviews = [reviewer.Review(False, f"Problem {n}.", 2, "Gap") for n in (1, 2, 3)]
        main.tick(self.sources)
        self.assertEqual(len(self.prompts), 3)
        self.assertTrue(pulls[0]["draft"])
        self.assertIn("Still not approved after 3 attempts", pulls[0]["body"])
        self.assertIn("Problem 3.", pulls[0]["body"])

    def test_pull_request_opens_without_a_review_when_claude_is_unavailable(self):
        self.issue(11)
        self.reviews = [reviewer.Unavailable("Claude isn't signed in on the server")]
        main.tick(self.sources)
        self.assertEqual(len(self.prompts), 1)
        self.assertIn("**Not reviewed.** Claude isn't signed in", pulls[0]["body"])

    def test_earlier_attempt_is_kept_when_a_later_one_breaks(self):
        self.issue(12)
        self.reviews = [reviewer.Review(False, "Handle zero.", 3, "Zero")]
        self.error, self.fail_from = runner.Failed("Out of time."), 2
        main.tick(self.sources)
        self.assertEqual(self.show("dobby/issue-12"), "a + b\n")
        self.assertIn("Still not approved after 1 attempt.", pulls[0]["body"])
        self.assertIn("didn't finish", pulls[0]["body"])

    def test_container_output_cannot_leak_secrets(self):
        (ROOT / "real").write_text("token github-secret")
        (ROOT / "link").symlink_to(ROOT / "real")
        self.assertEqual(runner.read(ROOT / "real"), "token [removed]")
        self.assertEqual(runner.read(ROOT / "link"), "")

    def test_no_change_is_answered_on_the_issue(self):
        self.issue(2)
        self.change = None
        main.tick(self.sources)
        self.assertEqual(pulls, [])
        self.assertIn("Summary.", comments[2][0]["body"])
        self.assertEqual(self.labels(2), ["bug", "dobby-done"])
        self.assertEqual(self.reviewed, [])

    def test_strangers_issue_is_declined(self):
        self.issue(3, user="stranger")
        self.assertFalse(main.tick(self.sources))
        self.assertEqual((self.prompts, self.labels(3)), ([], ["bug", "dobby-stuck"]))

    def test_failures_are_reported_without_leaking_details(self):
        for number, error, text in ((4, runner.Failed("Out of time."), "Out of time."),
                                    (5, RuntimeError("private path"), "The details are in its log")):  # fmt: skip
            self.issue(number)
            self.error = error
            main.tick(self.sources)
            self.assertIn(text, comments[number][0]["body"])
            self.assertNotIn("private path", comments[number][0]["body"])
            self.assertEqual(self.labels(number), ["bug", "dobby-stuck"])

    def test_interrupted_issue_is_queued_again(self):
        self.issue(6, label="dobby-working")
        self.assertTrue(main.tick(self.sources))
        self.assertEqual(self.labels(6), ["bug", "dobby-done"])

    def test_waits_while_the_model_is_down(self):
        self.issue(7)
        runner.model_up = lambda: False
        self.assertFalse(main.tick(self.sources))
        self.assertEqual(self.labels(7), ["bug", "dobby"])

    def test_untagged_repos_are_never_touched(self):
        main.tick(self.sources)
        self.assertTrue(touched)
        self.assertFalse([p for p in touched if "untagged" in p])


if __name__ == "__main__":
    unittest.main()
