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


SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "capsule-github"
FAKE_GH = r'''
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
with open(os.environ["GH_TEST_LOG"], "a") as stream:
    stream.write(json.dumps(args) + "\n")
responses = json.loads(Path(os.environ["GH_TEST_RESPONSES"]).read_text())
if args == ["repo", "view", "--json", "url"]:
    print(json.dumps(responses["repo"]))
    sys.exit(0)
assert args[0] == "api", args
assert args[args.index("--method") + 1] == "GET", args
endpoint = args[-1]
if endpoint == os.environ.get("GH_TEST_FAIL"):
    print(json.dumps([[{"id": 999, "body": "partial page"}]]))
    print("HTTP 403: unable to fetch next page", file=sys.stderr)
    sys.exit(1)
if endpoint == os.environ.get("GH_TEST_INVALID"):
    print("not JSON")
    sys.exit(0)
if "--paginate" in args:
    assert "--slurp" in args and "per_page=100" in endpoint, args
print(json.dumps(responses[endpoint]))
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
        self.issue = {"number": 12, "title": "Unicode: café", "body": "Details\n\nMore", "labels": [{"name": "bug"}], "assignees": [{"login": "alice"}], "comments": 101, "new_api_field": {"preserved": True}}
        self.responses = {
            "repo": {"url": "https://github.com/acme/app"},
            "repos/acme/app/issues?state=open&per_page=100": [[self.issue, {"number": 14, "pull_request": {}}], [{"number": 15}]],
            "repos/acme/app/issues/12": self.issue,
            "repos/acme/app/issues/12/comments?per_page=100": [[{"id": i, "body": f"Comment {i}"} for i in range(100)], [{"id": 100, "body": "Last page"}]],
            "repos/acme/app/pulls/14": {"number": 14, "body": "PR body", "head": {"sha": "abc"}, "labels": [{"name": "fix"}]},
            "repos/acme/app/issues/14/comments?per_page=100": [[{"id": 1, "body": "Conversation"}], [{"id": 2}]],
            "repos/acme/app/pulls/14/reviews?per_page=100": [[{"id": 3, "state": "CHANGES_REQUESTED", "body": "Please fix"}], [{"id": 4}]],
            "repos/acme/app/pulls/14/comments?per_page=100": [[{"id": 5, "path": "app.py", "line": 7, "diff_hunk": "@@ ...", "body": "Inline feedback"}], [{"id": 6, "in_reply_to_id": 5, "body": "Reply"}]],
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

    def test_list_filters_prs_and_preserves_fields_across_pages(self):
        result = self.run_cli("list-issues")
        path = Path(result.stdout.strip())
        self.assertEqual(path, self.default_path("issues-open.json"))
        data = json.loads(path.read_text())
        self.assertEqual(data["issues"], [self.issue, {"number": 15}])
        self.assertEqual(data["filters"], {"state": "open"})
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["source_url"], "https://github.com/acme/app/issues")
        self.assertTrue(data["fetched_at"].endswith("+00:00"))
        self.assertEqual(len(self.calls()), 2)  # no per-issue requests

    def test_issue_url_exports_all_comments_and_refreshes_same_file(self):
        result = self.run_cli("get-issue", "--issue", "https://github.com/acme/app/issues/12#issuecomment-100")
        path = Path(result.stdout.strip())
        data = json.loads(path.read_text())
        self.assertEqual(data["issue"], self.issue)
        self.assertEqual(len(data["comments"]), 101)
        self.assertEqual(data["comments"][-1]["body"], "Last page")
        self.assertTrue(all(call[0] == "api" for call in self.calls()))
        self.issue["body"] = "Updated"
        self.run_cli("get-issue", "--repo", "acme/app", "--issue", "12")
        self.assertEqual(json.loads(path.read_text())["issue"]["body"], "Updated")
        self.assertTrue(path.stat().st_mode & stat.S_IROTH, "capsule user must be able to read snapshots")
        self.assertEqual(list(path.parent.glob(".snapshot-*")), [])

    def test_pr_includes_conversation_reviews_and_inline_replies(self):
        result = self.run_cli("get-pr", "--pr", "14", "--output", "-")
        data = json.loads(result.stdout)
        self.assertEqual(data["pull_request"]["head"]["sha"], "abc")
        self.assertEqual(len(data["comments"]), 2)
        self.assertEqual(data["reviews"][0]["state"], "CHANGES_REQUESTED")
        self.assertEqual(len(data["reviews"]), 2)
        self.assertEqual(data["review_comments"][0]["path"], "app.py")
        self.assertEqual(data["review_comments"][1]["in_reply_to_id"], 5)
        self.assertFalse((self.project / ".capsule").exists())

    def test_enterprise_url_selects_host_and_separate_directory(self):
        result = self.run_cli("get-pr", "--pr", "https://git.acme.test/Acme/App/pull/14")
        self.assertEqual(Path(result.stdout.strip()), self.default_path("pr-14.json", host="git.acme.test"))
        for call in self.calls():
            self.assertEqual(call[call.index("--hostname") + 1], "git.acme.test")

    def test_explicit_repo_formats(self):
        for repo in ("acme/app", "github.com/acme/app", "https://github.com/acme/app.git"):
            with self.subTest(repo=repo):
                self.run_cli("get-issue", "--repo", repo, "--issue", "#12", "--output", "-")
        self.assertTrue(all(call[0] == "api" for call in self.calls()))

    def test_repo_inference_preserves_enterprise_host(self):
        self.responses["repo"]["url"] = "https://git.acme.test/acme/app"
        data = json.loads(self.run_cli("get-issue", "--issue", "12", "--output", "-").stdout)
        self.assertEqual(data["host"], "git.acme.test")
        for call in self.calls()[1:]:
            self.assertEqual(call[call.index("--hostname") + 1], "git.acme.test")

    def test_all_state_and_empty_result(self):
        self.responses["repos/acme/app/issues?state=all&per_page=100"] = [[]]
        result = self.run_cli("list-issues", "--state", "all")
        self.assertEqual(Path(result.stdout.strip()), self.default_path("issues-all.json"))
        self.assertEqual(json.loads(Path(result.stdout.strip()).read_text())["issues"], [])

    def test_default_snapshots_are_ignored_without_changing_project_gitignore(self):
        subprocess.run(["git", "init", "-q", str(self.project)], check=True, capture_output=True)
        ignore = self.project / ".gitignore"
        ignore.write_text("node_modules/\n")
        result = self.run_cli("get-issue", "--issue", "12")
        check = subprocess.run(["git", "check-ignore", result.stdout.strip()], cwd=self.project, capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertEqual(ignore.read_text(), "node_modules/\n")
        status = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=self.project, capture_output=True, text=True, check=True)
        self.assertNotIn(".capsule", status.stdout)

    def test_custom_output_creates_parent_and_leaves_no_default_directory(self):
        result = self.run_cli("get-issue", "--issue", "12", "--output", "context files/issue.json")
        path = self.project / "context files" / "issue.json"
        self.assertEqual(Path(result.stdout.strip()), path)
        self.assertEqual(json.loads(path.read_text())["issue"], self.issue)
        self.assertFalse((self.project / ".capsule").exists())

    def test_late_request_failure_preserves_previous_snapshot(self):
        self.run_cli("get-pr", "--pr", "14")
        path = self.default_path("pr-14.json")
        before = path.read_bytes()
        self.env["GH_TEST_FAIL"] = "repos/acme/app/pulls/14/comments?per_page=100"
        result = self.run_cli("get-pr", "--pr", "14", success=False)
        self.assertIn("HTTP 403", result.stderr)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(path.parent.glob(".snapshot-*")), [])

    def test_invalid_json_creates_no_snapshot(self):
        self.env["GH_TEST_INVALID"] = "repos/acme/app/issues/12/comments?per_page=100"
        result = self.run_cli("get-issue", "--issue", "12", success=False)
        self.assertIn("invalid JSON", result.stderr)
        self.assertFalse((self.project / ".capsule").exists())

    def test_unexpected_page_shape_is_an_error(self):
        self.responses["repos/acme/app/issues/12/comments?per_page=100"] = [{"message": "unexpected"}]
        result = self.run_cli("get-issue", "--issue", "12", success=False)
        self.assertIn("expected paginated arrays", result.stderr)
        self.assertFalse((self.project / ".capsule").exists())

    def test_conflicting_repo_and_wrong_item_kind_fail_before_gh(self):
        result = self.run_cli("get-issue", "--repo", "other/project", "--issue", "https://github.com/acme/app/issues/12", success=False)
        self.assertIn("conflicts", result.stderr)
        self.run_cli("get-issue", "--issue", "https://github.com/acme/app/pull/14", success=False)
        self.run_cli("get-pr", "--pr", "https://github.com/acme/app/issues/12", success=False)
        self.assertEqual(self.calls(), [])

    def test_issue_number_that_is_a_pr_redirects_to_get_pr(self):
        self.responses["repos/acme/app/issues/14"] = {"number": 14, "pull_request": {}}
        result = self.run_cli("get-issue", "--repo", "acme/app", "--issue", "14", success=False)
        self.assertIn("use get-pr", result.stderr)
        self.assertEqual(len(self.calls()), 1)

    def test_invalid_targets_fail_before_gh(self):
        for repo in ("acme/..", "../app", "https://user:password@github.com/acme/app", "https://github.com/acme/app/extra"):
            with self.subTest(repo=repo):
                self.run_cli("list-issues", "--repo", repo, success=False)
        for number in ("0", "-1", "12; touch planted", "https://github.com/acme/../issues/12"):
            with self.subTest(number=number):
                self.run_cli("get-issue", f"--issue={number}", success=False)
        self.assertEqual(self.calls(), [])

    def test_missing_gh_has_actionable_error(self):
        self.env["PATH"] = str(self.root / "no-executables")
        result = self.run_cli("get-issue", "--repo", "acme/app", "--issue", "12", success=False)
        self.assertIn("install GitHub CLI", result.stderr)
        self.assertFalse((self.project / ".capsule").exists())

    @unittest.skipUnless(shutil.which("zsh"), "zsh is required for the shell wrapper test")
    def test_sourced_wrapper_works_after_changing_directories(self):
        # Copy only tracked helpers; never source a user's local identity setup.
        helper_dir = self.root / "capsule" / "bin"
        helper_dir.mkdir(parents=True)
        for name in ("ccc-identities.sh", "ccc-auto.sh", "capsule-github"):
            shutil.copy2(SCRIPT.parent / name, helper_dir / name)
        self.responses_file.write_text(json.dumps(self.responses))
        result = subprocess.run(
            ["zsh", "-f", "-c", 'source capsule/bin/ccc-identities.sh; cd "project with spaces"; capsule-github get-issue --issue 12 --output -'],
            cwd=self.root, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["issue"], self.issue)


if __name__ == "__main__":
    unittest.main()
