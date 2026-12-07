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
    -d '{"user": "u1", "product": "p1", "qty": 1}' > /tmp/s2_4_order.out 2>&1 &
ORDER_PID=$!

sleep 2

echo "СТАН ПІД ЧАС ЗАТРИМКИ"
curl -sS "${BASE_URL}/tx-states" | python3 -m json.tool
echo ""

echo "stop the bank : sudo systemctl stop bank"
read -rp "press ENTER, when bank is stopped (30 sec..)"
echo ""

wait $ORDER_PID || true
echo "Результат фонового запиту POST /orders:"
cat /tmp/s2_4_order.out
echo ""

echo "СТАН ПІСЛЯ РІШЕННЯ COMMIT, ПОКИ БАНК ЗУПИНЕНИЙ"
echo "Запит: GET ${BASE_URL}/tx-states (shop=COMMIT, phase2_done=0, warehouse=COMMITTED, bank=error)"
curl -sS "${BASE_URL}/tx-states" | python3 -m json.tool
echo ""

echo "wait 1 minute"
echo " start the bank:   sudo systemctl start bank"
read -rp "press ENTER, when bank is up..."
echo ""

# Чекаємо 6 секунд, щоб фоновий цикл retry_phase2_loop (кожні 5 с) доставив COMMIT у Банк
echo "Чекаємо 6 с на фонову доставку COMMIT від координатора до Банку..."
sleep 6

echo "ЛОГИ після відновлення банку"
echo "Запит: GET ${BASE_URL}/logs"
curl -sS "${BASE_URL}/logs" | python3 -m json.tool
echo ""

echo "СТАН ТРАНЗАКЦІЇ ПІСЛЯ ВІДНОВЛЕННЯ БАНКУ"
echo "Запит: GET ${BASE_URL}/tx-states"
curl -sS "${BASE_URL}/tx-states" | python3 -m json.tool
echo ""

echo "Підсумковий стан (GET /state)"
curl -sS "${BASE_URL}/state" | python3 -m json.tool