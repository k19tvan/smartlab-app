#!/usr/bin/env bash
set -euo pipefail

# The GitOps validator trusts only this destination and registry.
if [[ "$GITOPS_REPOSITORY" != k19tvan/smartlab-gitops ||
      "$AWS_ACCOUNT_ID" != 735750518195 || "$AWS_REGION" != ap-southeast-2 ]]; then
  echo "Unexpected SmartLab GitOps repository, AWS account or region" >&2
  exit 1
fi

if [[ -n "$GITOPS_APP_CLIENT_ID" ]]; then
  # A missing private key would otherwise select the action's OIDC mode.
  if [[ "$HAS_APP_KEY" != true ]]; then
    echo "GitHub App authentication requires GITOPS_APP_PRIVATE_KEY" >&2
    exit 1
  fi
elif [[ "$HAS_DEPLOY_KEY" != true ]]; then
  echo "Set up the GitHub App or configure the legacy GITOPS_DEPLOY_KEY" >&2
  exit 1
fi
