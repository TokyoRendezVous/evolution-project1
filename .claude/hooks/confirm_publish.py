"""PreToolUse hook: ask the user before a command merges a PR or publishes a release.

It searches the whole command text, so a match inside a function, a compound command or even a
quoted string asks too. It guards against forgetting the rules in CLAUDE.md. It is not a security
boundary: see README.md for known ways around it.
"""

import json
import re
import sys

# Options between a program and its subcommand, such as `-R owner/repo` or `-C dir`.
OPTIONS = r"""(?:-\S+\s+(?:(?:"[^"]*"|'[^']*'|[^-\s"']\S*)\s+)?)*"""
# The rest of one simple command. `>&` is a redirection, not the end of the command.
REST = r"(?:>&|[^;|&\n])*"

MERGE = re.compile(
    rf"\bgh\s+{OPTIONS}pr\s+{OPTIONS}merge(?![\w-])"
    r"|/pulls/[^\s/]+/merge\b"
    r"|\brepos/\S+/merges\b"
    r"|\b(?:mergePullRequest|enablePullRequestAutoMerge|enqueuePullRequest)\b"
)
# `edit` can publish a draft release.
RELEASE = re.compile(
    rf"\bgh\s+{OPTIONS}release\s+{OPTIONS}(?:create|new|edit)\b"
    r"""|\btag_name["']?\s*[=:]"""
)
TAG_REF = re.compile(r"/git/refs/tags/|/git/refs\b.*refs/tags/", re.DOTALL)
PUSH = re.compile(rf"\bgit\s+{OPTIONS}push\b({REST})")
# A variable may hold a tag, so it counts as one.
TAG_ARGUMENT = re.compile(
    r"""--tags\b|--follow-tags\b|--mirror\b|refs/tags/|\stag\s|[\s:+"'](?:v\d|tags/)|\$"""
)


def reason_to_ask(command: str) -> "str | None":
    command = command.replace("\\\n", " ")
    if MERGE.search(command):
        return "这条命令会合并 PR。请确认你已在对话中同意合并这个 PR。"
    if (
        RELEASE.search(command)
        or TAG_REF.search(command)
        or any(TAG_ARGUMENT.search(push[1]) for push in PUSH.finditer(command))
    ):
        return "这条命令可能推送 tag 或发布版本。请确认你已在对话中同意发布。"
    return None


def main() -> None:
    reason = reason_to_ask(json.load(sys.stdin)["tool_input"]["command"])
    if reason:
        output = {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": reason,
        }
        print(json.dumps({"hookSpecificOutput": output}))


if __name__ == "__main__":
    main()
