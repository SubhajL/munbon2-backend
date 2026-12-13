#!/bin/bash
# Source this file to load credentials from environment
# Usage: source ./load-credentials.sh

EC2_HOST="${EC2_HOST:?Set EC2_HOST to the EC2 host}"
echo "Loading credentials from environment..."
echo "Make sure you have set:"
echo "  export POSTGRES_PASSWORD='your-password'"
echo "  export JWT_SECRET='your-jwt-secret'"
echo "  export REDIS_PASSWORD='your-redis-password'"

# Database configurations use environment variables
POSTGRES_USER="${POSTGRES_USER:-postgres}"
TIMESCALE_USER="${TIMESCALE_USER:-postgres}"
export DATABASE_URL="postgresql://${POSTGRES_USER}:${POSTGRES_PASSWORD}@${EC2_HOST}:${POSTGRES_PORT:-5432}/${POSTGRES_DB:-munbon_dev}"
export TIMESCALE_URL="postgresql://${TIMESCALE_USER}:${POSTGRES_PASSWORD}@${EC2_HOST}:${TIMESCALE_PORT:-5432}/${TIMESCALE_DB:-sensor_data}"
