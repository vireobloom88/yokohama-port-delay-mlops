terraform {
  required_version = ">= 1.5.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

provider "aws" {
  region = var.aws_region
}

data "aws_iam_role" "lambda_exec_role" {
  name = var.lambda_role_name
}

# 1. データ保存用 S3 バケット（SSE-S3無料暗号化・パブリックアクセス全ブロック）
resource "aws_s3_bucket" "ais_bucket" {
  bucket = var.bucket_name
}

resource "aws_s3_bucket_server_side_encryption_configuration" "ais_sse" {
  bucket = aws_s3_bucket.ais_bucket.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "ais_pab" {
  bucket                  = aws_s3_bucket.ais_bucket.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# 2. CloudWatch Logs（ログ肥大化による課金防止のため7日で自動削除）
resource "aws_cloudwatch_log_group" "lambda_log" {
  name              = "/aws/lambda/yokohama-ais-collector"
  retention_in_days = 7
}

# 3. AISデータ収集用 Lambda 関数（ARM64・128MB・タイムアウト8分）
resource "aws_lambda_function" "ais_collector" {
  function_name = "yokohama-ais-collector"
  role          = data.aws_iam_role.lambda_exec_role.arn
  handler       = "lambda_function.lambda_handler"
  runtime       = "python3.12"
  architectures = ["arm64"]

  filename         = "../lambda_function.zip"
  source_code_hash = filebase64sha256("../lambda_function.zip")

  memory_size = 128
  timeout     = 480

  environment {
    variables = {
      S3_BUCKET_NAME    = aws_s3_bucket.ais_bucket.id
      AISSTREAM_API_KEY = var.aisstream_api_key
    }
  }

  depends_on = [aws_cloudwatch_log_group.lambda_log]
}

# Lambda側の非同期エラー時再試行を無効化（二重起動防止）
resource "aws_lambda_function_event_invoke_config" "no_retry" {
  function_name                = aws_lambda_function.ais_collector.function_name
  maximum_event_age_in_seconds = 21600
  maximum_retry_attempts       = 0
}

# 4. EventBridge Scheduler（10分おき定期実行）
resource "aws_scheduler_schedule" "every_10min" {
  name       = "ais-collect-every-10min"
  group_name = "default"
  state      = "ENABLED"

  schedule_expression          = "rate(10 minutes)"
  schedule_expression_timezone = "Asia/Tokyo"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_function.ais_collector.arn
    role_arn = var.scheduler_role_arn

    retry_policy {
      maximum_retry_attempts = 0
    }
  }
}
