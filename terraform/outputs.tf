# UNAPPLIED AND UNVALIDATED. See the note at the top of main.tf.
output "alb_dns_name" { value = aws_lb.this.dns_name }
output "db_endpoint" { value = aws_db_instance.postgres.endpoint }
output "jwt_secret_arn" { value = aws_secretsmanager_secret.jwt_keys.arn }
