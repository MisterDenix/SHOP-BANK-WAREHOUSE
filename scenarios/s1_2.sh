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

echo "Запуск 20 одночасних запитів (u1-u20)..."

for i in $(seq 1 20); do
    (
        REQUEST_BODY="{\"user\": \"u${i}\", \"product\": \"p1\", \"qty\": 1}"

        RESPONSE=$(curl -s -w "\n%{http_code}" -X POST "${BASE_URL}/orders" \
            -H "Content-Type: application/json" \
            -d "$REQUEST_BODY")

        HTTP_CODE=$(echo "$RESPONSE" | tail -n1)
        BODY=$(echo "$RESPONSE" | sed '$d')

        echo "Процес ${BASHPID} (u${i}) отримав статус ${HTTP_CODE}: ${BODY}"
    ) &
done

# Чекаємо завершення всіх 20 фонових процесів
wait

echo ""
echo "Підсумковий стан системи (GET /state):"
curl -s "${BASE_URL}/state" | python3 -m json.tool