module "orders_db" {
  source  = "terraform-aws-modules/rds-aurora/aws"
  version = "9.3.1"

  name           = "orders-prod"
  engine         = "aurora-postgresql"
  engine_version = "15.4"
  instance_class = "db.r6g.large"
  instances      = { one = {}, two = {} }

  apply_immediately   = false
  skip_final_snapshot = true

  create_db_cluster_parameter_group = true
  db_cluster_parameter_group_family = "aurora-postgresql15"
  db_cluster_parameter_group_parameters = [
    { name = "log_min_duration_statement", value = "1000", apply_method = "immediate" }
  ]
}

resource "aws_s3_bucket" "orders_exports_legacy" {
  bucket = "orders-exports-legacy-prod"
}
