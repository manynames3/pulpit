#!/bin/bash
# Store the Claude API key that "claude-" answer models use, in SSM Parameter Store as a SecureString.
# The key is typed at a hidden prompt and piped to the AWS CLI, so it never lands in shell history,
# the process list, or git.
#
# Usage: ./scripts/set-anthropic-key.sh [environment]

set -e
NAME="/pulpit/${1:-dev}/anthropic_api_key"
read -rsp "Claude API key for $NAME: " KEY
echo
case "$KEY" in sk-ant-*) ;; *) echo "That does not look like a Claude API key (sk-ant-...)."; exit 1 ;; esac
printf '{"Name":"%s","Type":"SecureString","Overwrite":true,"Value":"%s"}' "$NAME" "$KEY" |
  aws ssm put-parameter --cli-input-json file:///dev/stdin >/dev/null
echo "Stored $NAME. The query Lambda reads it on its next cold start."
