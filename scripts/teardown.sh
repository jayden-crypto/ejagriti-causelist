#!/usr/bin/env bash
# Delete everything deploy.sh created. Safe to re-run.
set -uo pipefail

FUNCTION_NAME="${FUNCTION_NAME:-ejagriti-causelist}"
ROLE_NAME="${ROLE_NAME:-ejagriti-causelist-lambda}"
export AWS_REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-ap-south-1}}" AWS_PAGER=""

step() { echo "- $1"; }

step "daily schedule";    aws events remove-targets --rule "${FUNCTION_NAME}-daily" --ids causelist >/dev/null 2>&1
                          aws events delete-rule --name "${FUNCTION_NAME}-daily" 2>/dev/null
step "Function URL";      aws lambda delete-function-url-config --function-name "$FUNCTION_NAME" 2>/dev/null
step "function";          aws lambda delete-function --function-name "$FUNCTION_NAME" >/dev/null 2>&1
step "log group";         aws logs delete-log-group --log-group-name "/aws/lambda/${FUNCTION_NAME}" 2>/dev/null
step "role policy";       aws iam delete-role-policy --role-name "$ROLE_NAME" --policy-name cloudwatch-logs 2>/dev/null
step "role";              aws iam delete-role --role-name "$ROLE_NAME" 2>/dev/null

echo
if aws lambda get-function --function-name "$FUNCTION_NAME" >/dev/null 2>&1 \
   || aws iam get-role --role-name "$ROLE_NAME" >/dev/null 2>&1 \
   || aws events describe-rule --name "${FUNCTION_NAME}-daily" >/dev/null 2>&1; then
  echo "something is still there; check the AWS console" >&2
  exit 1
fi
echo "all ejagriti-causelist resources deleted in ${AWS_REGION}"
