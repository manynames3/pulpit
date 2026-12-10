resource "aws_cloudwatch_event_rule" "ingest_schedule" {
  name                = "pulpit-ingest-${var.environment}"
  description         = "Weekly sermon ingestion from YouTube"
  schedule_expression = var.ingest_schedule
  # YouTube blocks caption fetches from AWS, and live search reads only the
  # locally published S3 Vectors snapshot, so the weekly run adds nothing.
  state = "DISABLED"
  tags  = local.tags
}

resource "aws_cloudwatch_event_target" "ingest_lambda" {
  rule      = aws_cloudwatch_event_rule.ingest_schedule.name
  target_id = "IngestLambda"
  arn       = aws_lambda_function.ingest.arn
}

resource "aws_lambda_permission" "eventbridge_invoke" {
  statement_id  = "AllowEventBridgeInvoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.ingest.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.ingest_schedule.arn
}
