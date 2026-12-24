#!/usr/bin/env bash
# PreToolUse (Bash): this repository is personal. Block any git or gh command that
# would create history or publish under an identity other than the owner's personal one.
# Exit 2 blocks the command and shows stderr to Claude.
set -uo pipefail

EXPECTED_EMAIL="anuragdas95000@gmail.com"
EXPECTED_GITHUB="anuragdass"
EXPECTED_REMOTE="git@github.com:anuragdass/applywell.git"
EXPECTED_KEY_NAME="applywell_ed25519"

input=$(cat)
cmd=$(jq -r '.tool_input.command // empty' <<<"$input")
root="${CLAUDE_PROJECT_DIR:-$(pwd)}"

uses_git=false
uses_gh=false
grep -qE '(^|[^[:alnum:]_./-])git([[:space:]]|$)' <<<"$cmd" && uses_git=true
grep -qE '(^|[^[:alnum:]_./-])gh[[:space:]]' <<<"$cmd" && uses_gh=true
$uses_git || $uses_gh || exit 0

block() {
  echo "Blocked by .claude/hooks/git-identity.sh: $1" >&2
  echo "This repository must only use the personal identity ($EXPECTED_GITHUB <$EXPECTED_EMAIL>). See the Git section of CLAUDE.md." >&2
  exit 2
}

# 1. Never set or override the identity to anything but the personal one.
if grep -qE 'user\.email|GIT_(AUTHOR|COMMITTER)_EMAIL|--author' <<<"$cmd" && ! grep -qF "$EXPECTED_EMAIL" <<<"$cmd"; then
  # Reading the value is fine; writing a different one is not.
  if ! grep -qE 'git[[:space:]]+(-C[[:space:]]+[^[:space:]]+[[:space:]]+)?config[[:space:]]+(--(get|local|global|show-origin|list)[[:space:]]+)*user\.(email|name)[[:space:]]*($|[;&|)])' <<<"$cmd"; then
    block "the command sets a git identity that is not the personal one."
  fi
fi

# 2. Anything that writes history must run with the personal email in effect.
if $uses_git && grep -qE 'git[[:space:]]+(-[^[:space:]]+[[:space:]]+[^[:space:]]+[[:space:]]+)*(commit|merge|rebase|cherry-pick|revert|am|pull|tag|stash|push)([[:space:]]|$)' <<<"$cmd"; then
  current=$(git -C "$root" config user.email 2>/dev/null || true)
  if [ "$current" != "$EXPECTED_EMAIL" ]; then
    block "git user.email here is '${current:-unset}'. Run: git config --local user.email $EXPECTED_EMAIL"
  fi
fi

# 3. The GitHub CLI is not used in this project: on this machine it is logged in to a
#    different account. Read-only 'gh auth status' is the only exception.
if $uses_gh; then
  stripped=$(sed -E 's/gh[[:space:]]+auth[[:space:]]+status[^;&|)]*//g' <<<"$cmd")
  if grep -qE '(^|[^[:alnum:]_./-])gh[[:space:]]+[a-z]' <<<"$stripped"; then
    block "the GitHub CLI must not be used here; it belongs to another account. Use plain git over this repository's SSH key, and ask the user to do anything that needs the GitHub website or API."
  fi
fi

# 4. Talking to GitHub goes only through this repository's own SSH key and remote.
if $uses_git && grep -qE 'git[[:space:]]+(-[^[:space:]]+[[:space:]]+[^[:space:]]+[[:space:]]+)*(push|fetch|pull|clone|ls-remote|remote[[:space:]]+(add|set-url))([[:space:]]|$)' <<<"$cmd"; then
  if grep -qE 'remote[[:space:]]+(add|set-url)' <<<"$cmd"; then
    grep -qF "$EXPECTED_REMOTE" <<<"$cmd" || block "the only remote allowed is $EXPECTED_REMOTE."
  else
    remote=$(git -C "$root" remote get-url origin 2>/dev/null || true)
    [ "$remote" = "$EXPECTED_REMOTE" ] || block "'origin' is '${remote:-unset}', expected $EXPECTED_REMOTE."
    ssh_command=$(git -C "$root" config --local core.sshCommand 2>/dev/null || true)
    if ! grep -qF "$EXPECTED_KEY_NAME" <<<"$ssh_command" || ! grep -qF "IdentitiesOnly=yes" <<<"$ssh_command"; then
      block "core.sshCommand no longer pins this repository's SSH key ($EXPECTED_KEY_NAME). Restore it as described in the Git section of CLAUDE.md."
    fi
    if grep -qE 'GIT_SSH(_COMMAND)?=|core\.sshCommand|https://' <<<"$cmd"; then
      block "the command overrides how this repository connects to GitHub."
    fi
  fi
fi

exit 0
