#!/bin/bash
set -euo pipefail

if [ -f .state.env ]; then
    set -a
    source .state.env
    set +a
fi

BASE_URL="http://${SHOP_IP}:8080"

echo "Скидання стану системи"
curl -sS -X POST "${BASE_URL}/admin/reset" | python3 -m json.tool
echo ""

echo "Запит: POST ${BASE_URL}/orders (у фоні, триває DECISION_DELAY=30s)"
echo 'Тіло запиту : {"user": "u1", "product": "p1", "qty": 1}'
curl -sS -w "\nВідповідь замовлення HTTP статус (%{http_code})\n" -X POST "${BASE_URL}/orders" \
    -H "Content-Type: application/json" \
    -d '{"user": "u1", "product": "p1", "qty": 1}' > /tmp/s2_3_order.out 2>&1 &
ORDER_PID=$!


sleep 2

echo "ЖУРНАЛ ДО ПАДІННЯ МАГАЗИНУ"
echo "Запит: GET ${BASE_URL}/logs"
curl -sS "${BASE_URL}/logs" | python3 -m json.tool
echo ""

echo "Запит: GET ${BASE_URL}/tx-states"
curl -sS "${BASE_URL}/tx-states" | python3 -m json.tool
echo ""

echo "kill shop (sudo kill -9 \$(systemctl show --property MainPID --value shop))"
read -rp "press ENTER when shop is killed and restarted.."
echo ""

# Завершуємо фоновий curl і виводимо, що отримав клієнт при обриві з'єднання
wait $ORDER_PID || true
echo "Результат фонового запиту POST /orders:"
cat /tmp/s2_3_order.out
echo ""

# Коротка пауза на завершення recover_transactions() при старті
sleep 2

echo "ЖУРНАЛ ПІСЛЯ ПЕРЕЗАПУСКУ МАГАЗИНУ"
echo "Запит: GET ${BASE_URL}/logs"
curl -sS "${BASE_URL}/logs" | python3 -m json.tool
echo ""

echo "Запит: GET ${BASE_URL}/tx-states"
curl -sS "${BASE_URL}/tx-states" | python3 -m json.tool
echo ""

echo "Підсумковий стан (GET /state)"
curl -sS "${BASE_URL}/state" | python3 -m json.tool