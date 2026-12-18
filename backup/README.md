# SQLite snapshot image

Use after the GitOps backup chart and ECR repository are available. The normal main release workflow or a manual backup release builds this image and proposes its immutable digest on staging. It needs a read-only history volume and writable /work. The separate upload container uses EKS Pod Identity. Keep the legacy CronJob active until the handoff described in smartlab-gitops/infra/terraform/README.md.
