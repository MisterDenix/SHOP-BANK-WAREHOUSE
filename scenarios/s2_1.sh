#!/bin/bash
set -euo pipefail

if [ -f .state.env ]; then
    set -a
    source .state.env
    set +a
fi


BASE_URL="http://${SHOP_IP}:8080"


echo "Скидання стану системи"
curl -s -X POST "${BASE_URL}/admin/reset" | python3 -m json.tool
echo ""

echo "Запит POST ${BASE_URL}/orders"
echo 'Тіло запиту : {"user": "u1", "product": "p1", "qty": 1}'

RESP_1=$(curl -s -w "\n%{http_code}" -X POST "${BASE_URL}/orders" \
    -H "Content-Type: application/json" \
    -d '{"user": "u1", "product": "p1", "qty": 1}')

CODE_1=$(echo "$RESP_1" | tail -n1)
BODY_1=$(echo "$RESP_1" | sed '$d')

echo "Відповідь HTTP статус (${CODE_1}): ${BODY_1}"
echo ""

echo "Запит POST ${BASE_URL}/orders"
echo 'Тіло запиту : {"user": "u1", "product": "p1", "qty": 1}'

RESP_2=$(curl -s -w "\n%{http_code}" -X POST "${BASE_URL}/orders" \
    -H "Content-Type: application/json" \
    -d '{"user": "u1", "product": "p1", "qty": 1}')

CODE_2=$(echo "$RESP_2" | tail -n1)
BODY_2=$(echo "$RESP_2" | sed '$d')

echo "Відповідь HTTP статус (${CODE_2}): ${BODY_2}"
echo ""

echo "Запит GET ${BASE_URL}/logs"
echo "Відповідь:"
curl -s "${BASE_URL}/logs" | python3 -m json.tool
echo ""

echo "Запит GET ${BASE_URL}/tx-states"
curl -s "${BASE_URL}/tx-states" | python3 -m json.tool
echo ""
echo "Підсумковий стан "
curl -s "${BASE_URL}/state" | python3 -m json.tool