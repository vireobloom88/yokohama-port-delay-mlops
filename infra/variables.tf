variable "aws_region" {
  description = "AWSリージョン"
  type        = string
  default     = "ap-southeast-2"
}

variable "bucket_name" {
  description = "AISデータを保存するS3バケット名"
  type        = string
}

variable "aisstream_api_key" {
  description = "AISStream.io の APIキー"
  type        = string
  sensitive   = true
}

variable "lambda_role_name" {
  description = "Lambda実行用IAMロール名"
  type        = string
  default     = "PowerUserRole"
}

variable "scheduler_role_arn" {
  description = "EventBridge Scheduler実行用IAMロールのARN"
  type        = string
}
