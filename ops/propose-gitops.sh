#!/usr/bin/env bash
set -euo pipefail

keydir=$(mktemp -d)
trap 'rm -f "$keydir/id_ed25519" "$keydir/known_hosts"; rmdir "$keydir"' EXIT
chmod 700 "$keydir"
umask 077
printf '%s\n' "${GITOPS_DEPLOY_KEY:?Missing GitOps deploy key}" > "$keydir/id_ed25519"

# Retrieve GitHub's published host keys over verified HTTPS.
curl -fsSL https://api.github.com/meta |
  jq -er '.ssh_keys[] | select(startswith("ssh-ed25519 ")) | "github.com " + .' > "$keydir/known_hosts"
export GIT_SSH_COMMAND="ssh -i $keydir/id_ed25519 -o IdentitiesOnly=yes -o UserKnownHostsFile=$keydir/known_hosts -o StrictHostKeyChecking=yes"

worktree="$RUNNER_TEMP/smartlab-gitops"
git clone --single-branch --branch main git@github.com:k19tvan/smartlab-gitops.git "$worktree"
python3 ops/update-gitops-images.py --propose "$worktree" "$RUNNER_TEMP/smartlab-images.tsv" "$GITHUB_SHA"
