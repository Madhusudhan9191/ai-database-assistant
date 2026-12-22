output "vpc_id" {
  description = "VPC identifier"
  value       = aws_vpc.main.id
}

output "datasets_bucket_name" {
  description = "Private encrypted S3 bucket for dataset originals and exports"
  value       = aws_s3_bucket.datasets.bucket
}

output "ecr_backend_url" {
  description = "ECR repository URL for the backend container image"
  value       = aws_ecr_repository.backend.repository_url
}

output "ecs_cluster_name" {
  description = "ECS Fargate cluster name"
  value       = aws_ecs_cluster.main.name
}

output "alb_dns_name" {
  description = "HTTPS ALB DNS name (empty if certificate_arn was not provided)"
  value       = local.enable_alb ? aws_lb.main[0].dns_name : ""
}
