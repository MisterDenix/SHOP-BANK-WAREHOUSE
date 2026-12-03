#!/bin/bash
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
    aws ec2 authorize-security-group-ingress --region "$REGION" --group-id "$RDS_SG" --protocol tcp --port 5432 --source-group "$SG" > /dev/null
done

echo "created security groups: shop=$SHOP_SG, warehouse=$WAREHOUSE_SG, bank=$BANK_SG, rds=$RDS_SG"
echo "creating ec2 instances.."