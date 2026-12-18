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
branch="release/staging-$GITHUB_SHA"
git clone --single-branch --branch main git@github.com:k19tvan/smartlab-gitops.git "$worktree"
if git -C "$worktree" ls-remote --exit-code --heads origin "$branch" >/dev/null; then
  echo "Promotion branch already exists: $branch"
  exit 0
fi
git -C "$worktree" switch -c "$branch"

python3 ops/update-gitops-images.py "$worktree" "$RUNNER_TEMP/smartlab-images.tsv"
git -C "$worktree" add charts/smartlab-{web,core,recorder,backup}/values-staging.yaml
if git -C "$worktree" diff --cached --quiet; then
  echo "GitOps already points at these image digests."
  exit 0
fi
git -C "$worktree" -c user.name='SmartLab Release' -c user.email='smartlab-release@users.noreply.github.com' \
  commit -m "Deploy SmartLab staging ${GITHUB_SHA:0:12}"
git -C "$worktree" push origin "HEAD:refs/heads/$branch"
