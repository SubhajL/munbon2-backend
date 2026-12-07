#!/bin/bash

# Update Lambda environment variables for Munbon Data API to use EC2 database
# Required inputs: EC2_HOST, EC2_DB_PASSWORD and EXTERNAL_API_KEYS (comma-separated, no spaces).

echo "=== Updating Lambda Environment Variables for EC2 Database ==="
echo ""

STAGE="${1:-dev}"
SERVICE="munbon-data-api"

set +ax
unset lambda_db_password lambda_external_api_keys || exit 1
lambda_db_password="${EC2_DB_PASSWORD:?EC2_DB_PASSWORD: provide the approved credential before updating Lambda}"
lambda_external_api_keys="${EXTERNAL_API_KEYS:?EXTERNAL_API_KEYS: provide the comma-separated API key list before updating Lambda}"
lambda_db_host="${EC2_HOST:?EC2_HOST: provide the database host before updating Lambda}"
unset EC2_DB_PASSWORD DB_PASSWORD EXTERNAL_API_KEYS || exit 1

umask 077
lambda_env_dir=$(mktemp -d "${TMPDIR:-/tmp}/sensor-data-lambda-env.XXXXXXXX") || exit 1
lambda_env_file="$lambda_env_dir/environment.json"
trap 'rm -f -- "$lambda_env_file"; rmdir -- "$lambda_env_dir"' EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

if ! EC2_DB_PASSWORD="$lambda_db_password" EXTERNAL_API_KEYS="$lambda_external_api_keys" python3 -I - "$lambda_db_host" "$STAGE" <<'PYTHON' > "$lambda_env_file" 2>/dev/null
import json
import os
import sys

credential = os.environ["EC2_DB_PASSWORD"]
api_keys = os.environ["EXTERNAL_API_KEYS"]
if not credential.strip() or any(
    not item.strip() or item != item.strip() for item in api_keys.split(",")
):
    sys.exit(1)

environment = {
    "DB_HOST": sys.argv[1],
    "DB_PORT": "5432",
    "DB_NAME": "sensor_data",
    "DB_USER": "postgres",
    "DB_PASSWORD": credential,
    "EXTERNAL_API_KEYS": api_keys,
    "STAGE": sys.argv[2],
}
json.dump({"Variables": environment}, sys.stdout)
PYTHON
then
    echo "Could not prepare Lambda configuration" >&2
    exit 1
fi
unset lambda_db_password lambda_external_api_keys || exit 1

# Function to update environment variables for a Lambda function
update_function_env() {
    local function_name=$1
    echo "Updating: $function_name"
    
    aws lambda update-function-configuration \
        --function-name "$function_name" \
        --environment "file://$lambda_env_file" \
        --region ap-southeast-1 \
        > /dev/null 2>&1
    
    local status=$?
    if [ "$status" -eq 0 ]; then
        echo "✅ Updated $function_name"
    else
        echo "❌ Failed to update $function_name"
    fi
    return "$status"
}

# List of functions to update
functions=(
    "${SERVICE}-${STAGE}-waterLevelLatest"
    "${SERVICE}-${STAGE}-waterLevelTimeseries"
    "${SERVICE}-${STAGE}-waterLevelStatistics"
    "${SERVICE}-${STAGE}-moistureLatest"
    "${SERVICE}-${STAGE}-moistureTimeseries"
    "${SERVICE}-${STAGE}-moistureStatistics"
    "${SERVICE}-${STAGE}-aosLatest"
    "${SERVICE}-${STAGE}-aosTimeseries"
    "${SERVICE}-${STAGE}-aosStatistics"
    "${SERVICE}-${STAGE}-corsOptions"
)

echo "Updating environment variables for all functions..."
echo ""

failed_updates=0
for func in "${functions[@]}"; do
    update_function_env "$func" || failed_updates=$((failed_updates + 1))
done

if [ "$failed_updates" -gt 0 ]; then
    echo "=== Update FAILED for $failed_updates function(s) ===" >&2
    exit 1
fi

echo ""
echo "=== Update Complete ==="
echo ""
echo "Lambda functions are now configured to connect to EC2 PostgreSQL database:"
echo "- Host: $lambda_db_host"
echo "- Port: 5432"
echo "- Database: sensor_data"
echo ""
echo "Note: Make sure the EC2 security group allows connections from Lambda functions."
echo "You may need to:"
echo "1. Add Lambda's public IP to EC2 security group"
echo "2. Or use VPC configuration if Lambda and EC2 are in the same VPC"