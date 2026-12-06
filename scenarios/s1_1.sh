#!/bin/bash
set -euo pipefail

if [ -f .state.env ]; then
    set -a
    source .state.env
    set +a
fi

BASE_URL="http://${SHOP_IP}:8080"
REQUEST_BODY='{"user": "u1", "product": "p1", "qty": 1}'

#reset
echo "Reset:"
curl -s -X POST "${BASE_URL}/admin/reset"
echo ""
echo "Запит:"
echo "POST ${BASE_URL}/orders"
echo "Тіло запиту ${REQUEST_BODY}"


RESPONSE=$(curl -s -w "\n%{http_code}" -X POST "${BASE_URL}/orders" \
    -H "Content-Type: application/json" \
    -d "$REQUEST_BODY")

HTTP_CODE=$(echo "$RESPONSE" | tail -n1)
BODY=$(echo "$RESPONSE" | sed '$d')

echo "Відповідь:"
echo "HTTP статус: $HTTP_CODE"
echo "$BODY"
echo ""


echo "Запит:"
echo "GET ${BASE_URL}/state"
echo "Відповідь:"
curl -s "${BASE_URL}/state"