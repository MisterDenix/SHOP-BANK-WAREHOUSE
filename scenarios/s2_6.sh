#!/bin/bash
# сценарій 1.2 але с замірами часу

set -euo pipefail

if [ -f .state.env ]; then
    set -a
    source .state.env
    set +a
fi

BASE_URL="http://${SHOP_IP}:8080"
TMP_DIR=$(mktemp -d)
trap 'rm -rf "$TMP_DIR"' EXIT

echo "Скидання стану системи..."
curl -s -X POST "${BASE_URL}/admin/reset"
echo ""

echo "Запуск 20 одночасних запитів (u1-u20)..."

for i in $(seq 1 20); do
    (
        REQUEST_BODY="{\"user\": \"u${i}\", \"product\": \"p1\", \"qty\": 1}"

        RESPONSE=$(LC_NUMERIC=C curl -s -w "\n%{http_code}\n%{time_total}" -X POST "${BASE_URL}/orders" \
            -H "Content-Type: application/json" \
            -d "$REQUEST_BODY")

        TIME_TOTAL=$(echo "$RESPONSE" | tail -n1)
        HTTP_CODE=$(echo "$RESPONSE" | tail -n2 | head -n1)
        BODY=$(echo "$RESPONSE" | sed '$d' | sed '$d')

        echo "$TIME_TOTAL" > "${TMP_DIR}/time_${i}.txt"

        echo "Процес ${BASHPID} (u${i}) отримав статус ${HTTP_CODE} за ${TIME_TOTAL} с: ${BODY}"
    ) &
done

# Чекаємо завершення всіх 20 фонових процесів
wait

echo ""
python3 -c "
import glob
times = [float(open(f).read().strip().replace(',', '.')) for f in glob.glob('${TMP_DIR}/time_*.txt')]
avg_time = sum(times) / len(times) if times else 0
print(f'Середній час виконання одного замовлення: {avg_time:.4f} с (мін: {min(times):.4f} с, макс: {max(times):.4f} с)')
"

echo ""
echo "Підсумковий стан системи (GET /state):"
curl -s "${BASE_URL}/state" | python3 -m json.tool