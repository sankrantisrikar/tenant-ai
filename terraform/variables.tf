# UNAPPLIED AND UNVALIDATED. See the note at the top of main.tf.
variable "name" {
  type    = string
  default = "mtai"
}
variable "region" {
  type    = string
  default = "us-east-1"
}
variable "vpc_id" { type = string }
variable "public_subnet_ids" { type = list(string) }
variable "private_subnet_ids" { type = list(string) }
variable "certificate_arn" { type = string }
variable "image" {
  type        = string
  description = "Container image URI, for example an ECR image tag."
}
variable "allowed_cidrs" {
  type        = list(string)
  description = "Networks allowed to reach the load balancer."
}
variable "db_instance_class" {
  type    = string
  default = "db.t4g.micro"
}
variable "model_provider" {
  type    = string
  default = "stub"
}
