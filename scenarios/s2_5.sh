#!/bin/bash
set -euo pipefail

if [ -f .state.env ]; then
    set -a
    source .state.env
    set +a
fi

SHOP_URL="http://${SHOP_IP}:8080"
WH_URL="http://${WAREHOUSE_IP}:8081"
BK_URL="http://${BANK_IP}:8082"

echo "Скидання стану системи"
curl -sS -X POST "${BASE_URL}/admin/reset" | python3 -m json.tool
echo ""

echo "Замовлення від дев'яти клієнтів"
for i in {1..9}; do
    STATUS=$(curl -sS -o /dev/null -w "%{http_code}" -X POST "${SHOP_URL}/orders" \
        -H "Content-Type: application/json" \
        -d "{\"user\": \"u${i}\", \"product\": \"p1\", \"qty\": 1}")
    echo "Замовлення u${i} -> HTTP ${STATUS}"
done


echo "in shop instance: sudo sed -i 's/DECISION_DELAY=0/DECISION_DELAY=60/' /etc/shop-base.env && sudo systemctl restart shop"
read -rp "press ENTER, when DECISION_DELAY=60 ..."
echo ""

echo "Замовлення від u10 (довге)"
curl -sS -w "\nHTTP статус u10: %{http_code}\n" -X POST "${SHOP_URL}/orders" \
    -H "Content-Type: application/json" \
    -d '{"user": "u10", "product": "p1", "qty": 1}' > /tmp/s2_5_u10.out 2>&1 &
U10_PID=$!

# Чекаємо 2 секунди, щоб завершилась Фаза 1 і почався DECISION_DELAY=60
sleep 2

echo "Перевірка стану під час затримки"
TX_STATES=$(curl -sS "${SHOP_URL}/tx-states")
echo "Запит: GET ${SHOP_URL}/tx-states"
echo "$TX_STATES" | python3 -m json.tool

U11_BODY='{"user": "u11", "product": "p1", "qty": 1}'
echo "Спроба купівлі від u11 під час блокування"
echo "Запит: POST ${SHOP_URL}/orders"
echo "Tіло запиту ${U11_BODY}"
curl -sS -w "\nHTTP статус u11: %{http_code}\n" -X POST "${SHOP_URL}/orders" \
    -H "Content-Type: application/json" \
    -d '{"user": "u11", "product": "p1", "qty": 1}'
echo ""

echo "Очікування замовлення u10"
wait $U10_PID || true
cat /tmp/s2_5_u10.out
echo ""

echo "Стан транзакцій"
echo " GET ${SHOP_URL}/tx-states"
curl -sS "${SHOP_URL}/tx-states" | python3 -m json.tool
echo ""

echo "GET ${SHOP_URL}/state"
curl -sS "${SHOP_URL}/state" | python3 -m json.tool
