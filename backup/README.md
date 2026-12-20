# SQLite snapshot image

Use after the GitOps backup chart and ECR repository are available. The normal main release workflow or a manual backup release builds this image and proposes its immutable digest on staging. It needs a read-only history volume and writable /work. The separate upload container uses EKS Pod Identity. Keep the legacy CronJob active until the handoff described in smartlab-gitops/infra/terraform/README.md.

Set `DATABASE_PATH` to the absolute path of Core's SQLite file on the read-only
history mount. The default is `/data/history/history.sqlite3`. The snapshot
process opens the source in read-only mode. Use a separate writable `/work`
volume for the snapshot and upload metadata. A missing or relative source path
or a source that aliases an output file stops the backup before any output changes.
