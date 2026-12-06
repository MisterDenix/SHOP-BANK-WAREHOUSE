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
echo "stop the bank .."
read -rp "press ENTER when ready.."
echo ""


echo "Запит: POST ${BASE_URL}/orders"
echo 'Тіло запиту : {"user": "u1", "product": "p1", "qty": 1}'

RESP=$(curl -sS -w "\n%{http_code}" -X POST "${BASE_URL}/orders" \
    -H "Content-Type: application/json" \
    -d '{"user": "u1", "product": "p1", "qty": 1}')

CODE=$(echo "$RESP" | tail -n1)
BODY=$(echo "$RESP" | sed '$d')

echo "Відповідь HTTP статус (${CODE}): ${BODY}"
echo ""

echo "Запит: GET ${BASE_URL}/tx-states"
curl -sS "${BASE_URL}/tx-states" | python3 -m json.tool
echo ""
echo "type in bank instance: sudo systemctl stop bank"
read -rp "press ENTER when bank is up.."
echo ""

echo "Запит: GET ${BASE_URL}/tx-states"
curl -sS "${BASE_URL}/tx-states" | python3 -m json.tool
echo ""

echo "Підсумковий стан (GET /state)"
curl -sS "${BASE_URL}/state" | python3 -m json.tool