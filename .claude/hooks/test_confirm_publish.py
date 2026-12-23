import json
import subprocess
import sys
import unittest
from pathlib import Path

HOOK = Path(__file__).with_name("confirm_publish.py")


def run_hook(stdin: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(HOOK)], input=stdin, capture_output=True, encoding="utf-8", timeout=10
    )


def decision(command: str) -> "tuple[str, str] | None":
    result = run_hook(json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}))
    assert result.returncode == 0, result.stderr
    if not result.stdout:
        return None
    output = json.loads(result.stdout)["hookSpecificOutput"]
    assert output["hookEventName"] == "PreToolUse"
    return output["permissionDecision"], output["permissionDecisionReason"]


class ConfirmPublishTest(unittest.TestCase):
    def test_merging_asks(self):
        for command in (
            "gh pr merge 12 --squash",
            "gh -R owner/repo pr merge 12",
            "gh pr -R owner/repo merge 12",
            "cd repo && gh pr merge 12 --squash 2>&1 | tail -1",
            "m() { gh pr merge $1 --squash; }\nm 11\nm 9",
            "gh pr \\\n  merge 12",
            "gh api -X PUT repos/owner/repo/pulls/12/merge",
            'gh api -X PUT "repos/owner/repo/pulls/$n/merge"',
            "gh api -X POST repos/owner/repo/merges -f base=main -f head=x",
            "gh api graphql -f query='mutation { mergePullRequest(input: {}) { actor } }'",
            "gh api graphql -f query='mutation { enablePullRequestAutoMerge(input: {}) { x } }'",
            "gh api graphql -f query='mutation { enqueuePullRequest(input: {}) { actor } }'",
        ):
            with self.subTest(command):
                verdict, reason = decision(command)
                self.assertEqual(verdict, "ask")
                self.assertIn("合并 PR", reason)

    def test_publishing_asks(self):
        for command in (
            "git push origin v0.2.0",
            "git push origin refs/tags/v0.2.0 2>&1 | tail -2",
            "git push 2>&1 origin v0.2.0",
            "git push origin HEAD:refs/tags/v0.2.0",
            "git push origin tag v0.2.0",
            "git push origin :v0.1.0",
            "git push --tags",
            "git push --follow-tags origin main",
            "git push --mirror",
            "git push origin tags/v0.2.0",
            "git -C repo push origin v0.2.0",
            'git -C "my repo" push origin v0.2.0',
            'git push origin "$TAG"',
            "git tag -a v0.2.0 -m x && git push -q origin v0.2.0",
            "gh release create v0.2.0 --notes x",
            "gh release new v0.2.0",
            "gh release edit v0.2.0 --draft=false",
            "gh api repos/owner/repo/releases -f tag_name=v0.2.0",
            """echo '{"tag_name": "v0.2.0"}' | gh api repos/owner/repo/releases --input -""",
            "gh api repos/owner/repo/git/refs -f ref=refs/tags/v0.2.0 -f sha=abc",
            "gh api repos/owner/repo/git/refs \\\n  -f sha=abc \\\n  -f ref=refs/tags/v0.2.0",
            """gh api repos/o/r/git/refs --input - <<'E'\n{"ref": "refs/tags/v0.2.0"}\nE""",
            "gh api -X PATCH repos/owner/repo/git/refs/tags/v0.2.0 -f sha=abc",
        ):
            with self.subTest(command):
                verdict, reason = decision(command)
                self.assertEqual(verdict, "ask")
                self.assertIn("发布", reason)

    def test_everyday_commands_do_not_ask(self):
        for command in (
            "git push",
            "git push -q -u origin feat/12-short-name 2>&1 | grep -iE 'error|reject'",
            "git push -q -u origin docs/v0.1-retrospective; echo $?",
            "git push -q && git tag",
            "git merge origin/main",
            "git tag -l 'v*'",
            "git fetch --tags",
            "git ls-remote --tags origin",
            "gh pr view 12 --json state,mergedAt,mergeStateStatus",
            "gh pr create -t 'fix: merge duplicate jobs' -F body.md",
            "gh pr checks 12",
            "gh pr list --state merged",
            "gh release view v0.1.0",
            "gh api repos/owner/repo/pulls/12/comments",
            "just check",
        ):
            with self.subTest(command):
                self.assertIsNone(decision(command))

    def test_settings_run_this_hook_for_bash(self):
        root = HOOK.parents[2]
        settings = json.loads((root / ".claude/settings.json").read_text())
        (entry,) = settings["hooks"]["PreToolUse"]
        # "Bash" also covers shell commands of the Monitor tool, but not its WebSocket input.
        self.assertEqual(entry["matcher"], "Bash")
        (hook,) = entry["hooks"]
        (script,) = hook["args"]
        self.assertEqual(Path(script.replace("${CLAUDE_PROJECT_DIR}", str(root))), HOOK)
        self.assertEqual(hook["onFailure"], "block")

    def test_unreadable_input_fails(self):
        # With "onFailure": "block" in settings.json, a failure blocks the command.
        for stdin in ("", "not json", "{}"):
            with self.subTest(stdin):
                self.assertNotIn(run_hook(stdin).returncode, (0, 2))


if __name__ == "__main__":
    unittest.main()
