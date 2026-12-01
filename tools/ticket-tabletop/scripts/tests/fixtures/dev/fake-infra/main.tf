# Fake infra used only by ticket-tabletop tests.
resource "aws_ssm_parameter" "endpoint" {
  name  = "/fanflow/dev/endpoint"
  type  = "String"
  value = "https://api.fanflow.dev.example.internal"
}
resource "kubernetes_namespace" "fanflow" { metadata { name = "fanflow" } }

resource "aws_s3_bucket" "raw" {
  bucket = "dev-fanflow-raw"
}
