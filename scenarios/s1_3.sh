#!/bin/bash
set -euo pipefail

if [ -f .state.env ]; then
    set -a
    source .state.env
    set +a
fi

BASE_URL="http://${SHOP_IP}:8080"

echo "Скидання стану системи..."
curl -s -X POST "${BASE_URL}/admin/reset"
echo ""

echo "Подвійне натискання:"

for i in 1 2; do
    (
        REQUEST_BODY='{"user": "u1", "product": "p1", "qty": 1}'

        RESPONSE=$(curl -s -w "\n%{http_code}" -X POST "${BASE_URL}/orders" \
            -H "Content-Type: application/json" \
            -d "$REQUEST_BODY")

        HTTP_CODE=$(echo "$RESPONSE" | tail -n1)
        BODY=$(echo "$RESPONSE" | sed '$d')

        echo "Процес ${BASHPID} (u1) отримав статус ${HTTP_CODE}: ${BODY}"
    ) &
done

wait

echo ""
echo "Підсумковий стан системи (GET /state):"
curl -s "${BASE_URL}/state" | python3 -m json.tool