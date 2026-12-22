variable "aws_region" {
  description = "AWS region"
  type        = string
  default     = "us-east-1"
}

variable "project_name" {
  description = "Project name prefix for all resources"
  type        = string
  default     = "ai-db-assistant"
}

variable "environment" {
  description = "Environment name (dev, staging, prod)"
  type        = string
  default     = "dev"
}

variable "db_master_password" {
  description = "Master password for private RDS PostgreSQL (supply via TF_VAR_db_master_password or Secrets Manager, never commit)"
  type        = string
  sensitive   = true
}

variable "certificate_arn" {
  description = "ACM TLS certificate ARN for ALB HTTPS listener (required for HTTPS deployment)"
  type        = string
  default     = ""
}

variable "allowed_https_cidrs" {
  description = "CIDR blocks allowed to reach the HTTPS load balancer"
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "monthly_budget_limit" {
  description = "Monthly AWS budget alert threshold in USD (NOTE: alerts do NOT cap spending)"
  type        = string
  default     = "15"
}

variable "alert_email" {
  description = "Email for AWS budget notifications"
  type        = string
}
