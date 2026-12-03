"""Coarse CLI checks using a fake gh; no credentials or network needed."""

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "ccc-gh"
FAKE_GH = r'''
import json
import os
from pathlib import Path
import sys

root = Path(os.environ["CCC_GH_TEST_ROOT"])
args = sys.argv[1:]
with (root / "calls.jsonl").open("a") as stream:
    stream.write(json.dumps(args) + "\n")
key = " ".join(args[:2])
if args[0] == "api":
    key = "api"
    method_index = args.index("--method")
    method = args[method_index + 1]
    if method == "GET":
        assert "--paginate" in args and "--slurp" in args
    else:
        key = method + " " + args[method_index + 2]
        assert args[args.index("--input") + 1] == "-"
        assert args[args.index("--jq") + 1] == ".html_url"
        with (root / "bodies.jsonl").open("a") as stream:
            stream.write(json.dumps(json.load(sys.stdin)) + "\n")
else:
    assert "--json" in args
if key == os.environ.get("CCC_GH_TEST_FAIL"):
    print(json.dumps([[{"body": "partial page"}]]))
    print("HTTP 403: request failed", file=sys.stderr)
    sys.exit(1)
response = json.loads((root / "responses.json").read_text())[key]
if key == "repo view":
    # Like gh repo view, use its positional selector, not GH_REPO.
    response = response[args[2] if len(args) == 5 else ""]
print(response if key.startswith(("POST ", "PATCH ")) else json.dumps(response))
'''


class GithubExportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project with spaces"
        self.project.mkdir()
        fake = self.root / "gh"
        fake.write_text(f"#!{sys.executable}\n" + FAKE_GH)
        fake.chmod(0o755)
        self.env = {
            **os.environ,
            "PATH": str(self.root) + os.pathsep + os.environ.get("PATH", ""),
            "CCC_GH_TEST_ROOT": str(self.root),
        }
        self.env.pop("GH_REPO", None)
        self.issue = {"number": 12, "url": "https://github.com/acme/app/issues/12", "body": "Issue details", "comments": [{"body": "Discussion"}]}
        self.pr = {"number": 14, "url": "https://github.com/acme/app/pull/14", "body": "PR details", "comments": [{"body": "Discussion"}], "reviews": [{"state": "CHANGES_REQUESTED"}]}
        self.pages = [[{"id": 1, "path": "app.py", "line": 7, "body": "Fix this"}], [{"id": 2, "in_reply_to_id": 1, "body": "Reply"}]]
        self.responses = {
            "repo view": {"": {"url": "https://github.com/acme/app"}},
            "issue list": [self.issue], "issue view": self.issue,
            "pr list": [self.pr], "pr view": self.pr, "api": self.pages,
        }
        self.responses_file = self.root / "responses.json"
        self.responses_file.write_text(json.dumps(self.responses))

    def run_cli(self, *args, success=True):
        self.responses_file.write_text(json.dumps(self.responses))
        result = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=self.project, env=self.env, capture_output=True, text=True)
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
        return result

    def calls(self):
        path = self.root / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_supported_commands_export_readable_ignored_snapshots(self):
        subprocess.run(["git", "init", "-q", str(self.project)], check=True, capture_output=True)
        cases = [
            (["issue", "list", "--label", "bug", "--limit", "75"], "issue-list.json", [self.issue]),
            (["issue", "view", self.issue["url"]], "issue-12.json", self.issue),
            (["pr", "list"], "pr-list.json", [self.pr]),
            (["pr", "view"], "pr-14.json", {**self.pr, "reviewComments": self.pages[0] + self.pages[1]}),
        ]
        for args, filename, expected in cases:
            with self.subTest(command=args[:2]):
                printed = Path(self.run_cli(*args).stdout.strip())
                path = self.project / printed
                self.assertEqual(printed, Path(".capsule/github/acme/app") / filename)
                self.assertEqual(json.loads(path.read_text())["data"], expected)
        self.assertEqual(self.calls()[0][-4:], ["--label", "bug", "--limit", "75"])
        self.assertTrue(path.stat().st_mode & stat.S_IROTH)
        subprocess.run(["git", "check-ignore", "--quiet", str(path)], cwd=self.project, check=True)

    def test_repo_selection_and_output_overrides(self):
        self.responses["pr list"] = []
        self.env["GH_REPO"] = "git.acme.test/team/from-env"
        self.responses["repo view"].update({
            "git.acme.test/team/from-env": {"url": "https://git.acme.test/team/from-env"},
            "git.acme.test/team/fork": {"url": "https://git.acme.test/team/fork"},
        })
        result = self.run_cli("pr", "list")
        snapshot = json.loads((self.project / result.stdout.strip()).read_text())
        self.assertEqual(snapshot["source_url"], "https://git.acme.test/team/from-env")
        self.assertEqual(result.stdout.strip(), ".capsule/github/team/from-env/pr-list.json")

        result = self.run_cli("pr", "list", "-dRgit.acme.test/team/fork", "--output", "-")
        self.assertEqual(json.loads(result.stdout)["data"], [])
        self.assertEqual(json.loads(result.stdout)["source_url"], "https://git.acme.test/team/fork")

        self.pr.update(url="https://git.acme.test/team/fork/pull/45", number=45)
        result = self.run_cli("pr", "view", "feature-branch", "--repo", "git.acme.test/team/fork", "--output", "context files/pr.json")
        path = self.project / "context files/pr.json"
        self.assertEqual(Path(result.stdout.strip()), Path("context files/pr.json"))
        self.assertEqual(json.loads(path.read_text())["data"]["number"], 45)
        api = self.calls()[-1]
        self.assertEqual(api[api.index("--hostname") + 1], "git.acme.test")
        self.assertEqual(api[-1], "repos/team/fork/pulls/45/comments?per_page=100")
        outside = self.root / "outside.json"
        result = self.run_cli("issue", "view", "12", "--output", str(outside))
        self.assertEqual(Path(result.stdout.strip()), outside)

    def test_failed_refresh_preserves_previous_snapshot(self):
        path = self.project / self.run_cli("pr", "view", "14").stdout.strip()
        before = path.read_bytes()
        self.env["CCC_GH_TEST_FAIL"] = "api"
        result = self.run_cli("pr", "view", "14", success=False)
        self.assertIn("HTTP 403", result.stderr)
        self.assertEqual(path.read_bytes(), before)

    def test_disallowed_commands_and_formatting_never_reach_gh(self):
        for args in (("pr", "merge", "14"), ("api", "repos/acme/app"), ("pr", "view", "14", "--json", "title")):
            with self.subTest(args=args):
                self.run_cli(*args, success=False)
        self.assertEqual(self.calls(), [])

    def write_batch(self, actions, target="https://github.com/acme/app/pull/14"):
        filename = self.project / "review replies.json"
        filename.write_text(json.dumps({"target": target, "actions": actions}), encoding="utf-8")
        return str(filename)

    def test_apply_publishes_pr_and_issue_actions(self):
        body = '@reviewer\nFixed "quotes", `code`, $HOME, $(example), and café.\n'
        actions = [
            {"action": "comment", "body": body},
            {"action": "reply", "comment_id": 42, "body": "Fixed inline."},
            {"action": "description", "body": "Updated description."},
        ]
        endpoints = [
            "POST repos/acme/app/issues/14/comments",
            "POST repos/acme/app/pulls/14/comments/42/replies",
            "PATCH repos/acme/app/pulls/14",
        ]
        urls = [f"https://git.acme.test/acme/app/pull/14#result-{i}" for i in range(3)]
        self.responses.update(zip(endpoints, urls))
        self.env["GH_REPO"] = "wrong/repository"
        filename = self.write_batch(actions, "HTTPS://Git.Acme.Test/Acme/App/PULL/14/")
        before = Path(filename).read_bytes()
        result = self.run_cli("apply", filename, "--target", "https://git.acme.test/acme/app/pull/14")
        self.assertEqual(result.stdout.splitlines(), [f"{i}/3 {action['action']}: {url}" for i, (action, url) in enumerate(zip(actions, urls), 1)])
        for call, endpoint in zip(self.calls(), endpoints):
            self.assertEqual(call[:6], ["api", "--hostname", "git.acme.test", "--method", *endpoint.split()])
        self.assertEqual(Path(filename).read_bytes(), before)

        self.responses["POST repos/acme/app/issues/12/comments"] = self.issue["url"] + "#issuecomment-99"
        self.responses["PATCH repos/acme/app/issues/12"] = self.issue["url"]
        issue_actions = [actions[0], {"action": "description", "body": "Updated issue description."}]
        result = self.run_cli("apply", self.write_batch(issue_actions, self.issue["url"]), "--target", self.issue["url"].upper() + "/")
        self.assertEqual(result.stdout.splitlines()[-1], f"2/2 description: {self.issue['url']}")
        self.assertEqual(self.calls()[-2][2:6], ["github.com", "--method", "POST", "repos/acme/app/issues/12/comments"])
        self.assertEqual(self.calls()[-1][2:6], ["github.com", "--method", "PATCH", "repos/acme/app/issues/12"])
        bodies = [json.loads(line) for line in (self.root / "bodies.jsonl").read_text().splitlines()]
        self.assertEqual(bodies, [{"body": action["body"]} for action in actions + issue_actions])

    def test_apply_requires_matching_target_before_calling_gh(self):
        actions = [{"action": "comment", "body": "Ready."}]
        self.responses["POST repos/acme/app/issues/14/comments"] = self.pr["url"] + "#issuecomment-99"
        self.env["GH_ENTERPRISE_TOKEN"] = "fake-enterprise-token"
        self.env["GITHUB_ENTERPRISE_TOKEN"] = "another-fake-token"
        filename = self.write_batch(actions)
        result = self.run_cli("apply", filename, success=False)
        self.assertIn("--target", result.stderr)
        targets = [
            "https://attacker.example/acme/app/pull/14",
            "https://github.com/other/app/pull/14",
            "https://github.com/acme/other/pull/14",
            "https://github.com/acme/app/pull/15",
            "https://github.com/acme/app/issues/14",
        ]
        for target in targets:
            with self.subTest(target=target):
                filename = self.write_batch(actions, target)
                result = self.run_cli("apply", filename, "--target", self.pr["url"], success=False)
                self.assertIn("batch target does not match --target", result.stderr)
        self.assertEqual(self.calls(), [])

    def test_apply_validates_whole_batch_before_calling_gh(self):
        comment = {"action": "comment", "body": "Ready."}
        invalid_actions = [
            None, {}, {"action": "merge", "body": "No."},
            {"action": "comment", "body": " "}, {"action": "comment", "body": 123},
            {"action": "comment", "body": "Hi", "target": self.issue["url"]},
            {"action": "reply", "body": "Hi"},
            *[{"action": "reply", "body": "Hi", "comment_id": value} for value in (True, 0, -1, "42")],
        ]
        for action in invalid_actions:
            with self.subTest(action=action):
                result = self.run_cli("apply", self.write_batch([comment, action]), "--target", self.pr["url"], success=False)
                self.assertIn("action 2:", result.stderr)
        for target in (None, "14", self.pr["url"] + "#discussion_r42", "https://github.com/acme/app/pull/0", "https://user@github.com/acme/app/pull/14", "https://github.com/acme/../pull/14"):
            with self.subTest(target=target):
                self.run_cli("apply", self.write_batch([comment], target), "--target", self.pr["url"], success=False)
                self.run_cli("apply", self.write_batch([comment]), "--target", str(target), success=False)
        reply = {"action": "reply", "body": "Hi", "comment_id": 42}
        self.run_cli("apply", self.write_batch([comment, reply], self.issue["url"]), "--target", self.issue["url"], success=False)
        filename = Path(self.write_batch([]))
        for batch in ("{", "[]", "{}", json.dumps({"target": self.pr["url"], "actions": []}), json.dumps({"target": self.pr["url"], "actions": {}})):
            filename.write_text(batch)
            self.run_cli("apply", str(filename), "--target", self.pr["url"], success=False)
        self.run_cli("apply", success=False)
        self.run_cli("apply", "missing.json", "--target", self.pr["url"], success=False)
        self.assertEqual(self.calls(), [])

    def test_apply_stops_after_failure_without_retrying(self):
        actions = [
            {"action": "comment", "body": "Posted."},
            {"action": "reply", "comment_id": 42, "body": "Fails."},
            {"action": "description", "body": "Must not publish."},
        ]
        url = self.pr["url"] + "#issuecomment-99"
        self.responses["POST repos/acme/app/issues/14/comments"] = url
        self.env["CCC_GH_TEST_FAIL"] = "POST repos/acme/app/pulls/14/comments/42/replies"
        result = self.run_cli("apply", self.write_batch(actions), "--target", self.pr["url"], success=False)
        self.assertEqual(result.stdout, f"1/3 comment: {url}\n")
        self.assertIn("action 2 (reply) stopped: HTTP 403", result.stderr)
        self.assertIn("1 action(s) confirmed successful", result.stderr)
        self.assertIn("Check GitHub before retrying", result.stderr)
        self.assertIn("Do not rerun the unchanged batch", result.stderr)
        self.assertEqual(len(self.calls()), 2)

    @unittest.skipUnless(shutil.which("zsh"), "zsh is required for the shell wrapper test")
    def test_shell_helper_works_after_changing_directories(self):
        helper_dir = self.root / "capsule/bin"
        helper_dir.mkdir(parents=True)
        for name in ("ccc-identities.sh", "ccc-auto.sh", "ccc-gh"):
            shutil.copy2(SCRIPT.parent / name, helper_dir / name)
        result = subprocess.run(
            ["zsh", "-f", "-c", 'source capsule/bin/ccc-identities.sh; cd "project with spaces"; ccc-gh issue view 12 --output -'],
            cwd=self.root, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["data"], self.issue)


if __name__ == "__main__":
    unittest.main()
