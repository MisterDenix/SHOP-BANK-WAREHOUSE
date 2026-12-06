#!/bin/bash
set -euo pipefail

if [ -f .state.env ]; then
    set -a
    source .state.env
    set +a
fi

BASE_URL="http://${SHOP_IP}:8080"

echo "Скидування стану"
curl -s -X POST "${BASE_URL}/admin/reset"
echo ""