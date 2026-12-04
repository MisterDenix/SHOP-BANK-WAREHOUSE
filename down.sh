#!/bin/bash
set -uo pipefail

echo "Reading configuration..."
if [ -f .env ]; then
    set -a
    source .env
    set +a
fi

STATE_FILE="${STATE_FILE:-.deploy_state.env}"

if [ -f "$STATE_FILE" ]; then
    source "$STATE_FILE"
else
    echo "State file '$STATE_FILE' not found! Nothing to clean up or resources were already deleted."
    exit 1
fi

echo "Cleaning up resources in region: $REGION"

# 1. Terminate EC2 instances
EC2_IDS=()
for ID in "${SHOP_EC2:-}" "${WAREHOUSE_EC2:-}" "${BANK_EC2:-}"; do
    if [ -n "$ID" ] && [ "$ID" != "None" ]; then
        EC2_IDS+=("$ID")
    fi
done

if [ ${#EC2_IDS[@]} -gt 0 ]; then
    echo "Terminating EC2 instances: ${EC2_IDS[*]}..."
    aws ec2 terminate-instances --region "$REGION" --instance-ids "${EC2_IDS[@]}" > /dev/null 2>&1 || true
    echo "Waiting for EC2 instances to terminate..."
    aws ec2 wait instance-terminated --region "$REGION" --instance-ids "${EC2_IDS[@]}" 2>/dev/null || true
    echo "EC2 instances terminated."
fi

# 2. Delete RDS instance (must finish before deleting RDS_SG)
if [ -n "${RDS_ID:-}" ] && [ "$RDS_ID" != "None" ]; then
    echo "Deleting RDS instance: $RDS_ID (this takes 3-5 minutes)..."
    aws rds delete-db-instance \
        --region "$REGION" \
        --db-instance-identifier "$RDS_ID" \
        --skip-final-snapshot > /dev/null 2>&1 || true
    aws rds wait db-instance-deleted --region "$REGION" --db-instance-identifier "$RDS_ID" 2>/dev/null || true
    echo "RDS instance deleted."
fi

# 3. Empty and delete S3 bucket
if [ -n "${S3_BUCKET:-}" ] && [ "$S3_BUCKET" != "None" ]; then
    echo "Emptying and deleting S3 bucket: $S3_BUCKET..."
    aws s3 rm "s3://${S3_BUCKET}" --recursive --region "$REGION" > /dev/null 2>&1 || true
    aws s3api delete-bucket --bucket "$S3_BUCKET" --region "$REGION" > /dev/null 2>&1 || true
    echo "S3 bucket deleted."
fi

# 4. Delete Security Groups in reverse dependency order
# (rds-sg -> warehouse-sg & bank-sg -> shop-sg)
echo "Deleting Security Groups..."
for SG in "${RDS_SG:-}" "${WAREHOUSE_SG:-}" "${BANK_SG:-}" "${SHOP_SG:-}"; do
    if [ -n "$SG" ] && [ "$SG" != "None" ]; then
        aws ec2 delete-security-group --region "$REGION" --group-id "$SG" 2>/dev/null || true
        echo "Deleted SG: $SG"
    fi
done

# 5. Delete SSH key pair and local state files
if [ -n "${KEY_NAME:-}" ]; then
    echo "Deleting SSH key pair: $KEY_NAME..."
    aws ec2 delete-key-pair --region "$REGION" --key-name "$KEY_NAME" 2>/dev/null || true
    rm -f "${KEY_NAME}.pem"
fi

rm -f "$STATE_FILE" /tmp/ud_*.sh
echo "Cleanup complete! All resources removed."