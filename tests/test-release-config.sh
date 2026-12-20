#!/usr/bin/env bash
set -euo pipefail

# Synthetic availability flags only. No AWS or GitHub calls.
export AWS_ACCOUNT_ID=735750518195 AWS_REGION=ap-southeast-2
export GITOPS_REPOSITORY=k19tvan/smartlab-gitops GITOPS_APP_CLIENT_ID=fixture
export HAS_APP_KEY=true HAS_DEPLOY_KEY=false

reject() {
  if env "$@" bash ops/check-release-config.sh 2>/dev/null; then
    echo "Expected invalid release configuration to fail" >&2
    exit 1
  fi
}

bash ops/check-release-config.sh
HAS_DEPLOY_KEY=true bash ops/check-release-config.sh
GITOPS_APP_CLIENT_ID='' HAS_APP_KEY=false HAS_DEPLOY_KEY=true bash ops/check-release-config.sh
reject HAS_APP_KEY=false HAS_DEPLOY_KEY=true
reject GITOPS_APP_CLIENT_ID='' HAS_DEPLOY_KEY=false
reject GITOPS_REPOSITORY=''
reject GITOPS_REPOSITORY=k19tvan/smartlab-app
reject GITOPS_REPOSITORY=k19tvan/smartlab-gitops,another
reject AWS_ACCOUNT_ID=111111111111
reject AWS_REGION=us-east-1
