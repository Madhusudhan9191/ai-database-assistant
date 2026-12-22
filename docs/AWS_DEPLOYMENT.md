# AWS Thin-Slice Deployment Plan (Approval Required Before Apply)

> **Status:** Prepared locally only — **NOT applied**, no live AWS resources have been provisioned.  
> **Synthetic data only:** Do not upload real patient records or claim regulatory compliance.

## Planned Architecture (Smallest Secure Slice)
- **Single ECS Fargate service (`backend`)** running FastAPI (`0.25 vCPU`, `512 MB` RAM) with `/health` checks and 7-day CloudWatch log retention.
- **Optional HTTPS Application Load Balancer** (`TLS 1.3/1.2`, enabled when `certificate_arn` is supplied) — ECS only accepts port `8000` traffic from the ALB security group.
- **Private, encrypted S3 bucket** (`AES256`, versioning enabled, all public access blocked, HTTPS-only bucket policy) storing immutable uploaded originals and exports via IAM task role (`aidb/*` prefix only).
- **Private, encrypted RDS PostgreSQL 16.4** (`db.t3.micro`, `20 GB gp3`, `publicly_accessible = false`, 7-day automated backups, ingress from ECS security group only).
- **AWS Secrets Manager** references for `GROQ_API_KEY`, `JWT_SECRET`, and `METADATA_DATABASE_URL` (values populated out-of-band, never in `.tfvars`, source control, or Terraform outputs).

## Intended Profile, Region & Cost Estimate (Assumptions)
- **AWS profile / account:** `<set locally via AWS_PROFILE — not committed>`
- **Region:** `us-east-1` (configurable via `var.aws_region`)
- **Estimated monthly recurring cost (rough order-of-magnitude, on-demand pricing, single dev/demo environment):**
  - ECS Fargate (`0.25 vCPU`, `512 MB`, 24×7): ~\$9–10/mo
  - RDS `db.t3.micro` PostgreSQL (`20 GB gp3`, Single-AZ): ~\$0–15/mo depending on free-tier eligibility
  - ALB (if HTTPS listener enabled): ~\$16–20/mo
  - S3 (<1 GB synthetic data), Secrets Manager (3 secrets), ECR, CloudWatch Logs: ~\$2–4/mo
  - **Total:** ~\$27–49/mo if left running 24×7 (significantly less if destroyed after demo sessions).
- **Important:** An AWS Budget alert (`aws_budgets_budget.monthly`) is **notification-only — it is NOT a spending cap.**

## State Bootstrap (One-Time Prerequisite)
1. Create a private, versioned, AES256-encrypted S3 bucket for Terraform state (`block_public_access = all true`).
2. Create a DynamoDB table with partition key `LockID` (String) for state locking.
3. Uncomment and fill the `backend "s3"` block in [main.tf](../infra/main.tf).

## PostgreSQL Metadata Migration Path (Required Before Switching Off SQLite)
1. Apply [init_reconciliation_pg.sql](../scripts/init_reconciliation_pg.sql) once to the private RDS PostgreSQL database.
2. Export existing SQLite data if migrating with `export_sqlite_metadata_snapshot()` in [pg_adapter.py](../app/db/pg_adapter.py).
3. Runtime adapter note: `app/db/metadata_db.py` switches to `PgCompatConnection` when `METADATA_DB_BACKEND=postgres` and `METADATA_DATABASE_URL` are set. Both `scripts/init_reconciliation_pg.sql` and `defusedxml` are packaged into `backend/Dockerfile` / `requirements.txt`, and the built image was smoke-tested locally against disposable `postgres:16-alpine` (signup → import → reconcile → report → full container replacement → retrieval + 404 ownership isolation).

## Rollback, Backup/Restore & Cleanup
- **Rollback:** Pin previous immutable image digest tag in ECR and redeploy ECS task definition.
- **Backup/Restore:** RDS automated backups (7 days) + final snapshot enabled on destroy; S3 object versioning enabled for dataset originals.
- **Cleanup / Teardown:** Run `terraform destroy` after explicit approval (note: S3 versioned buckets must be emptied first, RDS final snapshot is created unless overridden, and Secrets Manager uses a 7-day recovery window).

## Approval Gate
Before running `terraform apply`, confirm:
1. Target AWS account/profile and region.
2. Whether to enable the HTTPS ALB (adds ~\$16–20/mo) and supply ACM `certificate_arn`.
3. Acceptance of estimated recurring cost and teardown plan.
