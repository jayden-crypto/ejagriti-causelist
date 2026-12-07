#!/usr/bin/env bash
# Deploy the cause-list Lambda behind a public Function URL (no API Gateway,
# no VPC, no NAT). Safe to re-run: it updates what already exists.
#
#   AWS_REGION=ap-south-1 ./scripts/deploy.sh
#
# Creates:
#   - IAM role  ejagriti-causelist-lambda   (trust: lambda.amazonaws.com)
#       inline policy: logs:CreateLogStream + logs:PutLogEvents on this
#       function's log group only (a scoped version of AWSLambdaBasicExecutionRole)
#   - Log group /aws/lambda/ejagriti-causelist (7-day retention)
#   - Function  ejagriti-causelist  python3.12 arm64, 256 MB, 15 s timeout
#   - Function URL (auth NONE) + the public invoke permissions it needs
#   - EventBridge rule ejagriti-causelist-daily (18:00 IST) unless SCHEDULE=0
set -euo pipefail
cd "$(dirname "$0")/.."

FUNCTION_NAME="${FUNCTION_NAME:-ejagriti-causelist}"
ROLE_NAME="${ROLE_NAME:-ejagriti-causelist-lambda}"
REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-ap-south-1}}"
ARCH="${ARCH:-arm64}"
LOG_GROUP="/aws/lambda/${FUNCTION_NAME}"
export AWS_REGION="$REGION" AWS_PAGER=""

command -v aws >/dev/null || { echo "aws CLI not found (brew install awscli)" >&2; exit 1; }
ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text)" \
  || { echo "AWS credentials not configured (aws configure)" >&2; exit 1; }
echo "account ${ACCOUNT_ID}, region ${REGION}"

# Always rebuild so the uploaded code matches the checkout.
ARCH="$ARCH" ./scripts/package.sh

# --- IAM role (least privilege) ---------------------------------------------
TRUST='{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}'
LOGS_POLICY=$(cat <<JSON
{"Version":"2012-10-17","Statement":[{"Effect":"Allow",
  "Action":["logs:CreateLogStream","logs:PutLogEvents"],
  "Resource":"arn:aws:logs:${REGION}:${ACCOUNT_ID}:log-group:${LOG_GROUP}:*"}]}
JSON
)
if ! aws iam get-role --role-name "$ROLE_NAME" >/dev/null 2>&1; then
  echo "creating role ${ROLE_NAME}"
  aws iam create-role --role-name "$ROLE_NAME" --assume-role-policy-document "$TRUST" \
    --description "ejagriti-causelist Lambda: write its own logs, nothing else" >/dev/null
  NEW_ROLE=1
fi
aws iam put-role-policy --role-name "$ROLE_NAME" --policy-name cloudwatch-logs --policy-document "$LOGS_POLICY"
ROLE_ARN="arn:aws:iam::${ACCOUNT_ID}:role/${ROLE_NAME}"

# --- log group (created here so the role needs no logs:CreateLogGroup) -------
aws logs create-log-group --log-group-name "$LOG_GROUP" 2>/dev/null || true
aws logs put-retention-policy --log-group-name "$LOG_GROUP" --retention-in-days 7

# --- function ---------------------------------------------------------------
if aws lambda get-function --function-name "$FUNCTION_NAME" >/dev/null 2>&1; then
  echo "updating code of ${FUNCTION_NAME}"
  aws lambda update-function-code --function-name "$FUNCTION_NAME" --zip-file fileb://dist/lambda.zip >/dev/null
  aws lambda wait function-updated-v2 --function-name "$FUNCTION_NAME"
  aws lambda update-function-configuration --function-name "$FUNCTION_NAME" \
    --runtime python3.12 --handler lambda_function.handler --memory-size 256 --timeout 15 \
    --role "$ROLE_ARN" >/dev/null
else
  echo "creating ${FUNCTION_NAME}"
  [[ -n "${NEW_ROLE:-}" ]] && { echo "waiting for the new IAM role to propagate..."; sleep 10; }
  ERR="$(mktemp)"
  for attempt in 1 2 3 4 5 6; do
    if aws lambda create-function --function-name "$FUNCTION_NAME" \
        --runtime python3.12 --architectures "$ARCH" --handler lambda_function.handler \
        --memory-size 256 --timeout 15 --role "$ROLE_ARN" \
        --zip-file fileb://dist/lambda.zip \
        --description "Public e-Jagriti cause lists, normalised (github.com/jayden-crypto/ejagriti-causelist)" \
        >/dev/null 2>"$ERR"; then
      break
    fi
    grep -q "cannot be assumed" "$ERR" || { cat "$ERR" >&2; exit 1; }
    echo "  role not ready yet (attempt ${attempt}); retrying in 5 s"; sleep 5
  done
fi
aws lambda wait function-active-v2 --function-name "$FUNCTION_NAME"

# One concurrent execution = the whole deployment stays within ~1 request/s to
# the portal. New accounts may not allow reserving concurrency; that's OK.
if aws lambda put-function-concurrency --function-name "$FUNCTION_NAME" \
    --reserved-concurrent-executions 1 >/dev/null 2>&1; then
  echo "reserved concurrency: 1"
else
  echo "note: could not reserve concurrency 1 (new accounts often can't); continuing without it"
fi

# --- Function URL -------------------------------------------------------------
if ! aws lambda get-function-url-config --function-name "$FUNCTION_NAME" >/dev/null 2>&1; then
  aws lambda create-function-url-config --function-name "$FUNCTION_NAME" --auth-type NONE \
    --cors '{"AllowOrigins":["*"],"AllowMethods":["GET","POST"],"AllowHeaders":["content-type"]}' >/dev/null
fi

# Add a resource-policy statement; "already exists" is fine, anything else is shown.
add_permission() {
  local out
  if ! out="$(aws lambda add-permission --function-name "$FUNCTION_NAME" "$@" 2>&1 >/dev/null)"; then
    if grep -q ResourceConflictException <<<"$out"; then return 0; fi
    echo "warning: add-permission $* failed:" >&2
    echo "$out" >&2
    return 1
  fi
}
add_permission --statement-id public-url --action lambda:InvokeFunctionUrl \
  --principal "*" --function-url-auth-type NONE
# Accounts created/updated after late 2025 also need lambda:InvokeFunction,
# limited to calls that arrive through the Function URL.
add_permission --statement-id public-url-invoke --action lambda:InvokeFunction \
  --principal "*" --invoked-via-function-url \
  || echo "  (if the URL answers 403 Forbidden, update the AWS CLI and re-run deploy.sh)" >&2

echo "resource policy statements:"
aws lambda get-policy --function-name "$FUNCTION_NAME" --query Policy --output text \
  | python3 -c 'import json,sys; [print("  -", s["Sid"], s["Action"]) for s in json.load(sys.stdin)["Statement"]]'

# --- daily schedule (stretch): tomorrow's cause list, every evening ------------
# EventBridge rule at 12:30 UTC = 18:00 IST, when the next day's lists are final.
# The rule passes a constant input; with no date, the handler fetches tomorrow
# (India time) in one portal request and writes the JSON summary to CloudWatch.
# Disable with SCHEDULE=0.
if [[ "${SCHEDULE:-1}" == "1" ]]; then
  RULE_NAME="${FUNCTION_NAME}-daily"
  SCHEDULE_COMMISSION="${SCHEDULE_COMMISSION:-NCDRC}"
  RULE_ARN="$(aws events put-rule --name "$RULE_NAME" --schedule-expression 'cron(30 12 * * ? *)' \
    --description "Fetch tomorrow's ${SCHEDULE_COMMISSION} cause list daily at 18:00 IST" \
    --query RuleArn --output text)"
  add_permission --statement-id eventbridge-daily --action lambda:InvokeFunction \
    --principal events.amazonaws.com --source-arn "$RULE_ARN"
  FUNCTION_ARN="$(aws lambda get-function --function-name "$FUNCTION_NAME" --query Configuration.FunctionArn --output text)"
  INPUT="$(printf '{"commission":"%s","single_request":true}' "$SCHEDULE_COMMISSION")"
  aws events put-targets --rule "$RULE_NAME" \
    --targets "$(python3 -c 'import json,sys; print(json.dumps([{"Id":"causelist","Arn":sys.argv[1],"Input":sys.argv[2]}]))' "$FUNCTION_ARN" "$INPUT")" >/dev/null
  echo "schedule: ${RULE_NAME} -> ${SCHEDULE_COMMISSION}, daily 18:00 IST"
fi

URL="$(aws lambda get-function-url-config --function-name "$FUNCTION_NAME" --query FunctionUrl --output text)"
echo
echo "Function URL: ${URL}"
echo "try: curl -s '${URL}?commission=NCDRC&court_id=1' | head -c 400"
