"""Exercise the real CLI with a fake gh executable; no network or login needed."""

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

args = sys.argv[1:]
with open(os.environ["GH_TEST_LOG"], "a") as stream:
    stream.write(json.dumps(args) + "\n")
responses = json.loads(Path(os.environ["GH_TEST_RESPONSES"]).read_text())
key = " ".join(args[:2])
if "--help" in args:
    print("Native gh help: " + key)
    sys.exit(0)
if args[0] == "api":
    assert args[args.index("--method") + 1] == "GET", args
    assert "--paginate" in args and "--slurp" in args, args
    key = args[-1]
else:
    assert key in ("issue list", "issue view", "pr list", "pr view", "repo view"), args
    assert "--json" in args, args
if key == os.environ.get("GH_TEST_FAIL"):
    print(json.dumps([[{"body": "partial page"}]]))
    print("HTTP 403: request failed", file=sys.stderr)
    sys.exit(1)
if key == os.environ.get("GH_TEST_INVALID"):
    print("not JSON")
    sys.exit(0)
print(json.dumps(responses[key]))
'''


class GithubExportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.project = self.root / "project with spaces"
        self.project.mkdir()
        executables = self.root / "bin"
        executables.mkdir()
        fake = executables / "gh"
        fake.write_text(f"#!{sys.executable}\n" + FAKE_GH)
        fake.chmod(0o755)
        self.log = self.root / "calls.jsonl"
        self.responses_file = self.root / "responses.json"
        self.env = {
            **os.environ,
            "PATH": str(executables) + os.pathsep + os.environ.get("PATH", ""),
            "GH_HOST": "github.com",
            "GH_TEST_LOG": str(self.log),
            "GH_TEST_RESPONSES": str(self.responses_file),
        }
        self.issue = {"number": 12, "url": "https://github.com/acme/app/issues/12", "title": "Unicode: café", "body": "Details\n\nMore", "labels": [{"name": "bug"}], "comments": [{"body": "Discussion"}], "futureField": {"preserved": True}}
        self.pr = {"number": 14, "url": "https://github.com/acme/app/pull/14", "headRefOid": "abc", "comments": [{"body": "Conversation"}], "reviews": [{"state": "CHANGES_REQUESTED", "body": "Please fix"}]}
        self.inline_endpoint = "repos/acme/app/pulls/14/comments?per_page=100"
        self.responses = {
            "repo view": {"url": "https://github.com/acme/app"},
            "issue list": [self.issue],
            "issue view": self.issue,
            "pr list": [self.pr],
            "pr view": self.pr,
            self.inline_endpoint: [
                [{"id": i, "path": "app.py", "line": 7, "diff_hunk": "@@ ...", "body": "Inline feedback"} for i in range(100)],
                [{"id": 100, "in_reply_to_id": 5, "body": "Reply"}],
            ],
        }

    def run_cli(self, *args, success=True):
        self.responses_file.write_text(json.dumps(self.responses))
        result = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=self.project, env=self.env, capture_output=True, text=True)
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
        return result

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def default_path(self, filename, host="github.com", repo="acme/app"):
        return self.project / ".capsule" / "github" / host / repo / filename

    def test_issue_list_forwards_filters_and_records_native_command(self):
        flags = ["--label", "bug", "--search", "error no:assignee", "--limit", "75", "--state", "all"]
        result = self.run_cli("issue", "list", *flags, "--repo", "acme/app")
        path = Path(result.stdout.strip())
        self.assertEqual(path, self.default_path("issue-list.json"))
        data = json.loads(path.read_text())
        self.assertEqual(data["data"], [self.issue])
        self.assertEqual(data["schema_version"], 2)
        self.assertTrue(data["fetched_at"].endswith("+00:00"))
        call, lookup = self.calls()
        self.assertEqual(call[-len(flags):], flags)
        self.assertEqual(call[call.index("--repo") + 1], "acme/app")
        self.assertEqual(data["command"], ["gh", *call])
        self.assertEqual(lookup, ["repo", "view", "acme/app", "--json", "url"])

    def test_pr_list_uses_native_defaults_without_fetching_inline_comments(self):
        data = json.loads(self.run_cli("pr", "list", "--output", "-").stdout)
        self.assertEqual(data["data"], [self.pr])
        self.assertNotIn("--limit", self.calls()[0])
        self.assertEqual([call[:2] for call in self.calls()], [["pr", "list"], ["repo", "view"]])

    def test_empty_list_resolves_explicit_enterprise_repo_with_short_flag(self):
        self.responses["issue list"] = []
        self.responses["repo view"] = {"url": "https://git.acme.test/team/fork"}
        result = self.run_cli("issue", "list", "-Rgit.acme.test/team/fork")
        path = Path(result.stdout.strip())
        self.assertEqual(path, self.default_path("issue-list.json", host="git.acme.test", repo="team/fork"))
        self.assertEqual(json.loads(path.read_text())["data"], [])
        self.assertEqual(self.calls()[1], ["repo", "view", "git.acme.test/team/fork", "--json", "url"])

    def test_issue_url_is_delegated_and_native_json_is_preserved(self):
        url = "https://github.com/acme/app/issues/12#issuecomment-100"
        result = self.run_cli("issue", "view", url)
        path = Path(result.stdout.strip())
        self.assertEqual(path, self.default_path("issue-12.json"))
        self.assertEqual(json.loads(path.read_text())["data"], self.issue)
        self.assertEqual(self.calls()[0][-1], url)
        self.assertEqual(len(self.calls()), 1)
        self.issue["body"] = "Updated"
        self.run_cli("issue", "view", "12")
        self.assertEqual(json.loads(path.read_text())["data"]["body"], "Updated")

    def test_empty_draft_list_keeps_repo_from_combined_short_flags(self):
        self.responses["pr list"] = []
        self.responses["repo view"] = {"url": "https://git.acme.test/team/fork"}
        self.run_cli("pr", "list", "-dRgit.acme.test/team/fork", "--output", "-")
        self.assertEqual(self.calls()[1], ["repo", "view", "git.acme.test/team/fork", "--json", "url"])

    def test_pr_view_current_branch_adds_all_inline_pages_and_replies(self):
        data = json.loads(self.run_cli("pr", "view", "--output", "-").stdout)
        native, api = self.calls()
        self.assertEqual(native[:2], ["pr", "view"])
        self.assertEqual(len(native), 4)  # no positional argument; gh resolves the branch
        self.assertEqual(api[-1], self.inline_endpoint)
        self.assertEqual(data["data"]["headRefOid"], "abc")
        self.assertEqual(data["data"]["comments"], self.pr["comments"])
        self.assertEqual(data["data"]["reviews"], self.pr["reviews"])
        self.assertEqual(len(data["data"]["reviewComments"]), 101)
        self.assertEqual(data["data"]["reviewComments"][-1]["in_reply_to_id"], 5)
        self.assertFalse((self.project / ".capsule").exists())

    def test_inline_fetch_uses_resolved_pr_repo_host_and_number(self):
        self.pr.update(url="https://git.acme.test/team/fork/pull/45", number=45)
        endpoint = "repos/team/fork/pulls/45/comments?per_page=100"
        self.responses[endpoint] = [[]]
        result = self.run_cli("pr", "view", "feature-branch", "--repo=git.acme.test/team/fork")
        path = Path(result.stdout.strip())
        self.assertEqual(path, self.default_path("pr-45.json", host="git.acme.test", repo="team/fork"))
        native, api = self.calls()
        self.assertEqual(native[-1], "feature-branch")
        self.assertEqual(api[api.index("--hostname") + 1], "git.acme.test")
        self.assertEqual(api[-1], endpoint)

    def test_failed_inline_fetch_preserves_previous_snapshot(self):
        self.run_cli("pr", "view", "14")
        path = self.default_path("pr-14.json")
        before = path.read_bytes()
        self.env["GH_TEST_FAIL"] = self.inline_endpoint
        result = self.run_cli("pr", "view", "14", success=False)
        self.assertIn("HTTP 403", result.stderr)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(path.parent.glob(".snapshot-*")), [])

    def test_native_gh_failure_is_reported_without_saving(self):
        self.env["GH_TEST_FAIL"] = "issue list"
        result = self.run_cli("issue", "list", "--search", "test", success=False)
        self.assertIn("HTTP 403", result.stderr)
        self.assertEqual(len(self.calls()), 1)
        self.assertFalse((self.project / ".capsule").exists())

    def test_invalid_json_and_bad_page_shapes_create_no_snapshot(self):
        self.env["GH_TEST_INVALID"] = "issue view"
        result = self.run_cli("issue", "view", "12", success=False)
        self.assertIn("invalid JSON", result.stderr)
        self.responses[self.inline_endpoint] = [{"message": "unexpected"}]
        result = self.run_cli("pr", "view", "14", success=False)
        self.assertIn("paginated comment arrays", result.stderr)
        self.assertFalse((self.project / ".capsule").exists())

    def test_only_approved_command_pairs_run(self):
        for args in (("issue", "create"), ("pr", "merge", "14"), ("api", "repos/acme/app"), ("repo", "view"), ("list-issues",)):
            with self.subTest(args=args):
                result = self.run_cli(*args, success=False)
                self.assertIn("supported commands", result.stderr)
        self.assertEqual(self.calls(), [])

    def test_json_formatting_flags_cannot_replace_snapshot_data(self):
        for args in (("--json", "title"), ("--json=title",), ("--jq", ".title"), ("-q.title",), ("--template", "{{.title}}"), ("-t{{.title}}",)):
            with self.subTest(args=args):
                result = self.run_cli("issue", "view", "12", *args, success=False)
                self.assertIn("controls JSON output", result.stderr)
        self.assertEqual(self.calls(), [])

    def test_native_help_and_wrapper_help_do_not_export(self):
        self.assertIn("--output", self.run_cli("--help").stdout)
        self.assertEqual(self.calls(), [])
        result = self.run_cli("pr", "view", "--help")
        self.assertIn("Native gh help: pr view", result.stdout)
        self.assertIn("--output", result.stdout)
        self.assertEqual(self.calls(), [["pr", "view", "--help"]])
        self.assertFalse((self.project / ".capsule").exists())

    def test_default_snapshots_are_ignored_and_readable_by_capsule(self):
        subprocess.run(["git", "init", "-q", str(self.project)], check=True, capture_output=True)
        ignore = self.project / ".gitignore"
        ignore.write_text("node_modules/\n")
        result = self.run_cli("issue", "view", "12")
        path = Path(result.stdout.strip())
        check = subprocess.run(["git", "check-ignore", str(path)], cwd=self.project, capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertEqual(ignore.read_text(), "node_modules/\n")
        self.assertTrue(path.stat().st_mode & stat.S_IROTH)
        status = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=self.project, capture_output=True, text=True, check=True)
        self.assertNotIn(".capsule", status.stdout)

    def test_custom_output_is_not_forwarded_to_gh(self):
        result = self.run_cli("issue", "view", "12", "--output=context files/issue.json")
        path = self.project / "context files" / "issue.json"
        self.assertEqual(Path(result.stdout.strip()), path)
        self.assertEqual(json.loads(path.read_text())["data"], self.issue)
        self.assertEqual(self.calls()[0][-1], "12")
        self.assertFalse((self.project / ".capsule").exists())

    def test_missing_gh_has_actionable_error(self):
        self.env["PATH"] = str(self.root / "no-executables")
        result = self.run_cli("issue", "view", "12", success=False)
        self.assertIn("install GitHub CLI", result.stderr)
        self.assertFalse((self.project / ".capsule").exists())

    @unittest.skipUnless(shutil.which("zsh"), "zsh is required for the shell wrapper test")
    def test_sourced_wrapper_works_after_changing_directories(self):
        helper_dir = self.root / "capsule" / "bin"
        helper_dir.mkdir(parents=True)
        for name in ("ccc-identities.sh", "ccc-auto.sh", "ccc-gh"):
            shutil.copy2(SCRIPT.parent / name, helper_dir / name)
        self.responses_file.write_text(json.dumps(self.responses))
        result = subprocess.run(
            ["zsh", "-f", "-c", 'source capsule/bin/ccc-identities.sh; cd "project with spaces"; ccc-gh issue view 12 --output -'],
            cwd=self.root, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["data"], self.issue)


if __name__ == "__main__":
    unittest.main()
