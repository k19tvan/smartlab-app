#!/usr/bin/env bash
set -euo pipefail

read -r -a services <<< "${1:?Expected service names}"
release_file="$RUNNER_TEMP/smartlab-images.tsv"
: > "$release_file"

aws ecr get-login-password --region "$AWS_REGION" |
  docker login --username AWS --password-stdin "$ECR_REGISTRY"

for service in "${services[@]}"; do
  case "$service" in
    web) dockerfile=frontend/Dockerfile ;;
    core) dockerfile=backend/Dockerfile ;;
    backup) dockerfile=backup/Dockerfile ;;
    recorder) dockerfile=recorder/Dockerfile ;;
    *) echo "Unsupported service: $service" >&2; exit 1 ;;
  esac
  repository="smartlab-$service"
  image="$ECR_REGISTRY/$repository"

  set +e
  digest=$(aws ecr describe-images --repository-name "$repository" \
    --image-ids "imageTag=$GITHUB_SHA" --query 'imageDetails[0].imageDigest' \
    --output text 2>"$RUNNER_TEMP/smartlab-ecr-error")
  status=$?
  set -e
  if (( status != 0 )); then
    if ! grep -q 'ImageNotFoundException' "$RUNNER_TEMP/smartlab-ecr-error"; then
      cat "$RUNNER_TEMP/smartlab-ecr-error" >&2
      exit "$status"
    fi
    docker buildx build --platform linux/amd64 --file "$dockerfile" \
      --tag "$image:$GITHUB_SHA" --push .
    digest=$(aws ecr describe-images --repository-name "$repository" \
      --image-ids "imageTag=$GITHUB_SHA" --query 'imageDetails[0].imageDigest' --output text)
  fi

  [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]
  printf '%s\t%s@%s\n' "$service" "$image" "$digest" >> "$release_file"
  printf -- '- `%s@%s`\n' "$image" "$digest" >> "$GITHUB_STEP_SUMMARY"
done
