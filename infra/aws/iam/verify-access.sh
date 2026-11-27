#!/usr/bin/env bash
# Checks that the deploying identity has the access in ucp-dev-fn-deployer.json and nothing wider.
# Creates nothing: it asks IAM to evaluate each action. Run it after the policies are attached.
set -uo pipefail

account="$(aws sts get-caller-identity --query Account --output text)"
me="$(aws sts get-caller-identity --query Arn --output text)"
failures=0

# Without this, every "denied" check below would pass for the wrong reason.
if ! aws iam simulate-principal-policy --policy-source-arn "$me" --action-names sts:GetCallerIdentity > /dev/null 2>&1; then
  echo "This identity may not evaluate its own access yet, so the deployer policy is not attached."
  exit 2
fi

# check <allowed|denied> <action> <resource> [context entries...]
check() {
  local want="$1" action="$2" resource="$3"; shift 3
  local decision
  decision="$(aws iam simulate-principal-policy --policy-source-arn "$me" --action-names "$action" \
    --resource-arns "$resource" ${1:+--context-entries "$@"} \
    --query 'EvaluationResults[0].EvalDecision' --output text 2>&1 | tail -1)"
  local got="denied"; [ "$decision" = "allowed" ] && got="allowed"
  if [ "$got" = "$want" ]; then echo "ok    $want  $action"; else echo "WRONG wanted $want, got $decision  $action on $resource"; failures=$((failures + 1)); fi
}

regiregion="ContextKeyName=aws:RequestedRegion,ContextKeyValues=us-east-1,ContextKeyType=string"
boundary="ContextKeyName=iam:PermissionsBoundary,ContextKeyValues=arn:aws:iam::$account:policy/ucp-dev-fn-boundary,ContextKeyType=string"
to_lambda="ContextKeyName=iam:PassedToService,ContextKeyValues=lambda.amazonaws.com,ContextKeyType=string"
to_ecs="ContextKeyName=iam:PassedToService,ContextKeyValues=ecs-tasks.amazonaws.com,ContextKeyType=string"

echo "== needed for the development environment"
check allowed lambda:CreateFunction "arn:aws:lambda:us-east-1:$account:function:ucp-dev-fn-gateway"
check allowed lambda:CreateFunctionUrlConfig "arn:aws:lambda:us-east-1:$account:function:ucp-dev-fn-gateway"
check allowed lambda:GetLayerVersion "arn:aws:lambda:us-east-1:$account:layer:LambdaAdapterLayerArm64:30"
check allowed rds:CreateDBCluster "arn:aws:rds:us-east-1:$account:cluster:ucp-dev-fn-database"
check allowed rds:EnableInternetAccessGateway "arn:aws:rds:us-east-1:$account:cluster:ucp-dev-fn-database"
check allowed rds-db:connect "arn:aws:rds-db:us-east-1:$account:dbuser:cluster-EXAMPLE/ucp"
check allowed secretsmanager:CreateSecret "arn:aws:secretsmanager:us-east-1:$account:secret:ucp-dev-fn/settings-AbCdEf"
check allowed s3:CreateBucket "arn:aws:s3:::ucp-dev-fn-files-0a1b2c3d"
check allowed logs:CreateLogGroup "arn:aws:logs:us-east-1:$account:log-group:/ucp-dev-fn/gateway"
check allowed guardduty:CreateMalwareProtectionPlan "*" "$region"
check allowed cloudfront:CreateDistribution "*"
check allowed iam:CreateRole "arn:aws:iam::$account:role/ucp-dev-fn-gateway" "$boundary"
check allowed iam:PassRole "arn:aws:iam::$account:role/ucp-dev-fn-gateway" "$to_lambda"
check allowed polly:SynthesizeSpeech "*" "$region"  # voice (M11), tried from this machine with UCP_SPEECH=aws
check allowed transcribe:StartStreamTranscriptionWebSocket "*" "$region"

echo "== must stay out of reach"
check denied iam:CreateRole "arn:aws:iam::$account:role/ucp-dev-fn-gateway"
check denied iam:CreateRole "arn:aws:iam::$account:role/something-else" "$boundary"
check denied iam:PassRole "arn:aws:iam::$account:role/ucp-dev-fn-gateway" "$to_ecs"
check denied iam:CreateUser "arn:aws:iam::$account:user/anyone"
check denied iam:AttachUserPolicy "$me"
check denied s3:DeleteBucket "arn:aws:s3:::another-teams-bucket"
check denied secretsmanager:GetSecretValue "arn:aws:secretsmanager:us-east-1:$account:secret:another-teams-secret-AbCdEf"
check denied rds:DeleteDBCluster "arn:aws:rds:us-east-1:$account:cluster:another-teams-database"
check denied lambda:DeleteFunction "arn:aws:lambda:us-east-1:$account:function:another-teams-function"


[ "$failures" = 0 ] && echo "All checks passed." || { echo "$failures check(s) did not match."; exit 1; }
