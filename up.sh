#!/bin/bash
set -euo pipefail
echo "reading .env"
if [ -f .env ]; then
    set -a
    source .env
    set +a
else 
echo "no .env file found!"
exit 1
fi

echo "deploying system.."
echo "creating security groups.."

VPC_ID=$(aws ec2 describe-vpcs \
    --region "$REGION" \
    --filters "Name=isDefault,Values=true" \
    --query "Vpcs[0].VpcId" \
    --output text)

# shop security group
SHOP_SG=$(aws ec2 create-security-group \
--region "$REGION" \
--description "allows http 8080 and ssh for me" \
--group-name "shop-sg" \
--vpc-id "$VPC_ID" \
--query "GroupId" \
--output text)

aws ec2 authorize-security-group-ingress --region "$REGION" --group-id "$SHOP_SG" --protocol tcp --port 8080 --cidr 0.0.0.0/0 > /dev/null
aws ec2 authorize-security-group-ingress --region "$REGION" --group-id "$SHOP_SG" --protocol tcp --port 22 --cidr "$OWNER_IP" > /dev/null

# warehouse sg
WAREHOUSE_SG=$(aws ec2 create-security-group \
--region "$REGION" \
--description "allows http 8081 only from inside vpc and ssh for me" \
--group-name "warehouse-sg" \
--vpc-id "$VPC_ID" \
--query "GroupId" \
--output text)

aws ec2 authorize-security-group-ingress --region "$REGION" --group-id "$WAREHOUSE_SG" --protocol tcp --port 8081 --source-group "$SHOP_SG" > /dev/null
aws ec2 authorize-security-group-ingress --region "$REGION" --group-id "$WAREHOUSE_SG" --protocol tcp --port 22 --cidr "$OWNER_IP" > /dev/null


# bank sg
BANK_SG=$(aws ec2 create-security-group \
--region "$REGION" \
--description "allows http 8082 only from inside vpc and ssh for me" \
--group-name "bank-sg" \
--vpc-id "$VPC_ID" \
--query "GroupId" \
--output text)

aws ec2 authorize-security-group-ingress --region "$REGION" --group-id "$BANK_SG" --protocol tcp --port 8082 --source-group "$SHOP_SG" > /dev/null
aws ec2 authorize-security-group-ingress --region "$REGION" --group-id "$BANK_SG" --protocol tcp --port 22 --cidr "$OWNER_IP" > /dev/null

# db sg
RDS_SG=$(aws ec2 create-security-group \
    --region "$REGION" \
    --description "allows DB access only from services" \
    --group-name "rds-sg" \
    --vpc-id "$VPC_ID" \
    --query "GroupId" \
    --output text)

for SG in "$SHOP_SG" "$WAREHOUSE_SG" "$BANK_SG"; do
    aws ec2 authorize-security-group-ingress --region "$REGION" --group-id "$RDS_SG" --protocol tcp --port 3306 --source-group "$SG" > /dev/null
done

echo "created security groups: shop=$SHOP_SG, warehouse=$WAREHOUSE_SG, bank=$BANK_SG, rds=$RDS_SG"

echo "creating RDS db.."
RDS_ID="lab6-rds"
aws rds create-db-instance \
    --region "$REGION" \
    --db-instance-identifier "$RDS_ID" \
    --db-instance-class db.t3.micro \
    --engine "$RDS_ENGINE_NAME" \
    --master-username "$DB_USER" \
    --master-user-password "$DB_PASS" \
    --db-name "shop" \
    --allocated-storage 20 \
    --vpc-security-group-ids "$RDS_SG" \
    --no-multi-az \
    --no-publicly-accessible \
    --backup-retention-period 0 > /dev/null

aws rds wait db-instance-available --region "$REGION" --db-instance-identifier "$RDS_ID"
RDS_ENDPOINT=$(aws rds describe-db-instances --region "$REGION" --db-instance-identifier "$RDS_ID" \
    --query "DBInstances[0].Endpoint.Address" --output text)

echo "rds created"


generate_userdata() {
    local SERVICE_NAME="$1"
    local PORT="$2"
    local DB_NAME="$3"
    local EXTRA_ENV="$4"
    local OUT_FILE="$5"

    cat <<EOF > "$OUT_FILE"
#!/bin/bash
exec > /var/log/user-data.log 2>&1
set -euxo pipefail

dnf install -y git mariadb105 python3-pip

# db schema creation
mysql -h "${RDS_ENDPOINT}" -u "${DB_USER}" -p"${DB_PASS}" -e "CREATE DATABASE IF NOT EXISTS ${DB_NAME};"

# creating env for systemd
cat <<EOT > /etc/${SERVICE_NAME}-base.env
SERVICE_NAME=${SERVICE_NAME}
PORT=${PORT}
DB_HOST=${RDS_ENDPOINT}
DB_PORT=3306
DB_USER=${DB_USER}
DB_PASS=${DB_PASS}
DB_NAME=${DB_NAME}
AWS_DEFAULT_REGION=${REGION}
${EXTRA_ENV}
EOT

touch /etc/${SERVICE_NAME}.env


git clone -b "${BRANCH}" "${REPO_URL}" /opt/app
python3 -m venv /opt/venv
/opt/venv/bin/pip install --upgrade pip
/opt/venv/bin/pip install -r /opt/app/services/requirements.txt

# sevice as systemd 
cat <<EOT > /etc/systemd/system/${SERVICE_NAME}.service
[Unit]
Description=Lab6 ${SERVICE_NAME} FastAPI service
After=network.target

[Service]
Type=simple
WorkingDirectory=/opt/app/services/${SERVICE_NAME}
EnvironmentFile=/etc/${SERVICE_NAME}-base.env
EnvironmentFile=-/etc/${SERVICE_NAME}.env
ExecStart=/opt/venv/bin/uvicorn app:app --host 0.0.0.0 --port ${PORT}
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
EOT

systemctl daemon-reload
systemctl enable ${SERVICE_NAME}
systemctl start ${SERVICE_NAME}
EOF
}

echo "creating ec2 instances.."

aws ec2 delete-key-pair --region "$REGION" --key-name "$KEY_NAME" 2>/dev/null || true
rm -f "${KEY_NAME}.pem"

# ssh key generation
aws ec2 create-key-pair \
    --region "$REGION" \
    --key-name "$KEY_NAME" \
    --query "KeyMaterial" \
    --output text > "${KEY_NAME}.pem"

chmod 400 "${KEY_NAME}.pem"
echo "SSH key generated(in aws shell actions->download file): $(pwd)/${KEY_NAME}.pem"


AMI_ID=$(aws ec2 describe-images --region "$REGION" --owners amazon \
    --filters "Name=name,Values=al2023-ami-2023.*-x86_64" "Name=state,Values=available" \
    --query "sort_by(Images, &CreationDate)[-1].ImageId" --output text)
echo "Amazon Linux 2023 AMI: $AMI_ID"

generate_userdata "warehouse" "8081" "warehouse" "" "/tmp/ud_warehouse.sh"
generate_userdata "bank" "8082" "bank" "" "/tmp/ud_bank.sh"

WAREHOUSE_EC2=$(aws ec2 run-instances --region "$REGION" \
    --image-id "$AMI_ID" --instance-type t3.micro --key-name "$KEY_NAME" \
    --security-group-ids "$WAREHOUSE_SG" \
    --iam-instance-profile Name=LabInstanceProfile \
    --user-data file:///tmp/ud_warehouse.sh \
    --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=${PROJECT_PREFIX}-warehouse}]" \
    --query "Instances[0].InstanceId" --output text)

BANK_EC2=$(aws ec2 run-instances --region "$REGION" \
    --image-id "$AMI_ID" --instance-type t3.micro --key-name "$KEY_NAME" \
    --security-group-ids "$BANK_SG" \
    --iam-instance-profile Name=LabInstanceProfile \
    --user-data file:///tmp/ud_bank.sh \
    --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=${PROJECT_PREFIX}-bank}]" \
    --query "Instances[0].InstanceId" --output text)

aws ec2 wait instance-running --region "$REGION" --instance-ids "$WAREHOUSE_EC2" "$BANK_EC2"

WAREHOUSE_PRIV_IP=$(aws ec2 describe-instances --region "$REGION" --instance-ids "$WAREHOUSE_EC2" \
    --query "Reservations[0].Instances[0].PrivateIpAddress" --output text)
BANK_PRIV_IP=$(aws ec2 describe-instances --region "$REGION" --instance-ids "$BANK_EC2" \
    --query "Reservations[0].Instances[0].PrivateIpAddress" --output text)

echo "Warehouse Private IP: $WAREHOUSE_PRIV_IP | Bank Private IP: $BANK_PRIV_IP"

echo "creating s3 bucket.."
ACCOUNT_ID=$(aws sts get-caller-identity --query "Account" --output text)
S3_BUCKET="reva-lab6-receipts-${ACCOUNT_ID}-$(date +%s)"
aws s3api create-bucket --bucket "$S3_BUCKET" --region "$REGION" > /dev/null
echo "S3 Bucket: $S3_BUCKET"


SHOP_EXTRA_ENV="S3_BUCKET=${S3_BUCKET}
WAREHOUSE_URL=http://${WAREHOUSE_PRIV_IP}:8081
BANK_URL=http://${BANK_PRIV_IP}:8082
DECISION_DELAY=0
USE_2PC=true"

generate_userdata "shop" "8080" "shop" "$SHOP_EXTRA_ENV" "/tmp/ud_shop.sh"

# скрипт резервного копіювання всіх 3 БД (shop, warehouse, bank) у S3 з префіксом backups/
cat <<'EOF' >> /tmp/ud_shop.sh

cat <<'EOT' > /opt/app/backup_db.sh
#!/bin/bash
set -euo pipefail

set -a
source /etc/shop-base.env
[ -f /etc/shop.env ] && source /etc/shop.env
set +a

TIMESTAMP=$(date -u +"%Y-%m-%d_%H-%M-%S")

for DB in shop warehouse bank; do
    DUMP_FILE="/tmp/${DB}_${TIMESTAMP}.sql.gz"
    S3_URI="s3://${S3_BUCKET}/backups/${DB}_${TIMESTAMP}.sql.gz"

    MYSQL_PWD="${DB_PASS}" mysqldump \
        -h "${DB_HOST}" \
        -P "${DB_PORT:-3306}" \
        -u "${DB_USER}" \
        --single-transaction \
        --no-tablespaces \
        --set-gtid-purged=OFF \
        "${DB}" | gzip > "${DUMP_FILE}"

    aws s3 cp "${DUMP_FILE}" "${S3_URI}" --only-show-errors
    rm -f "${DUMP_FILE}"
    echo "[$(date -u)] Backup uploaded: ${S3_URI}"
done
EOT

chmod +x /opt/app/backup_db.sh

# Systemd сервіс та таймер для автоматичного бекапу (щогодини + через 2 хв після старту)
cat <<'EOT' > /etc/systemd/system/db-backup.service
[Unit]
Description=Backup RDS databases (shop, warehouse, bank) to S3
After=network-online.target shop.service

[Service]
Type=oneshot
ExecStart=/opt/app/backup_db.sh
EOT

cat <<'EOT' > /etc/systemd/system/db-backup.timer
[Unit]
Description=Periodic RDS backup to S3

[Timer]
OnBootSec=2min
OnUnitActiveSec=1h
Unit=db-backup.service

[Install]
WantedBy=timers.target
EOT

systemctl daemon-reload
systemctl enable --now db-backup.timer
EOF

SHOP_EC2=$(aws ec2 run-instances --region "$REGION" \
    --image-id "$AMI_ID" --instance-type t3.micro --key-name "$KEY_NAME" \
    --security-group-ids "$SHOP_SG" \
    --iam-instance-profile Name=LabInstanceProfile \
    --user-data file:///tmp/ud_shop.sh \
    --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=shop}]" \
    --query "Instances[0].InstanceId" --output text)

aws ec2 wait instance-running --region "$REGION" --instance-ids "$SHOP_EC2"

SHOP_PUB_IP=$(aws ec2 describe-instances --region "$REGION" --instance-ids "$SHOP_EC2" \
    --query "Reservations[0].Instances[0].PublicIpAddress" --output text)
WAREHOUSE_PUB_IP=$(aws ec2 describe-instances --region "$REGION" --instance-ids "$WAREHOUSE_EC2" \
    --query "Reservations[0].Instances[0].PublicIpAddress" --output text)
BANK_PUB_IP=$(aws ec2 describe-instances --region "$REGION" --instance-ids "$BANK_EC2" \
    --query "Reservations[0].Instances[0].PublicIpAddress" --output text)

echo "services started"

rm -f /tmp/ud_warehouse.sh /tmp/ud_bank.sh /tmp/ud_shop.sh

#save state
cat <<EOF > "$STATE_FILE"
REGION="$REGION"
S3_BUCKET="$S3_BUCKET"
RDS_ID="$RDS_ID"
SHOP_EC2="$SHOP_EC2"
WAREHOUSE_EC2="$WAREHOUSE_EC2"
BANK_EC2="$BANK_EC2"
SHOP_SG="$SHOP_SG"
WAREHOUSE_SG="$WAREHOUSE_SG"
BANK_SG="$BANK_SG"
RDS_SG="$RDS_SG"
KEY_NAME="$KEY_NAME"
SHOP_IP="$SHOP_PUB_IP"
EOF


echo "Shop API:      http://${SHOP_PUB_IP}:8080"
echo "SSH Shop:      ssh -i ${KEY_NAME}.pem ec2-user@${SHOP_PUB_IP}"
echo "SSH Warehouse: ssh -i ${KEY_NAME}.pem ec2-user@${WAREHOUSE_PUB_IP}"
echo "SSH Bank:      ssh -i ${KEY_NAME}.pem ec2-user@${BANK_PUB_IP}"
echo "deploy complete"