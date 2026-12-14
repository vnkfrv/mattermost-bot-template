#!/bin/bash
# Одноразовый стенд для живой проверки: Mattermost + PostgreSQL в Docker, бот — процессом
# из копии этой папки (его запускает tests/live_run.py).
#   tests/live_stand.sh up    — поднять сервер, создать команду, каналы, пользователей и бота
#   tests/live_stand.sh down  — удалить всё, что создал up
# Рабочие .env и база не используются. BOT_SRC — откуда взять код бота (по умолчанию эта
# папка); так же можно проверить прежнюю версию: git archive HEAD | tar -x -C <папка>.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
SRC=${BOT_SRC:-$ROOT}
DIR=${LIVE_DIR:-${TMPDIR:-/tmp}/template_live}
MM=template-live-mm PG=template-live-pg NET=template-live
IMAGE=${MM_IMAGE:-mattermost/mattermost-team-edition:11.10.1}
MM_PORT=8073 BOT_PORT=18093

down() {
  docker rm -f -v $MM $PG >/dev/null 2>&1 || true
  docker network rm $NET >/dev/null 2>&1 || true
  rm -rf "$DIR"
}

up() {
  down
  mkdir -p "$DIR/bot"
  PASSWORD="Aa1!$(openssl rand -hex 12)"
  docker network create $NET >/dev/null
  docker run -d --name $PG --network $NET -e POSTGRES_USER=mm -e POSTGRES_PASSWORD=mm -e POSTGRES_DB=mm \
    postgres:16-alpine >/dev/null
  docker run -d --platform linux/amd64 --name $MM --network $NET -p 127.0.0.1:$MM_PORT:8065 \
    -e MM_SQLSETTINGS_DRIVERNAME=postgres \
    -e "MM_SQLSETTINGS_DATASOURCE=postgres://mm:mm@$PG:5432/mm?sslmode=disable" \
    -e MM_SERVICESETTINGS_SITEURL=http://localhost:$MM_PORT -e MM_SERVICESETTINGS_ENABLELOCALMODE=true \
    -e MM_SERVICESETTINGS_ENABLEBOTACCOUNTCREATION=true -e MM_SERVICESETTINGS_ENABLEUSERACCESSTOKENS=true \
    -e MM_SERVICESETTINGS_ALLOWEDUNTRUSTEDINTERNALCONNECTIONS=host.docker.internal \
    -e MM_RATELIMITSETTINGS_ENABLE=false $IMAGE >/dev/null
  for _ in $(seq 90); do curl -sf http://localhost:$MM_PORT/api/v4/system/ping >/dev/null && break; sleep 2; done
  ctl() { docker exec $MM mmctl --local "$@"; }
  ctl team create --name test --display-name Test >/dev/null
  ctl user create --email tester@test.io --username tester --password "$PASSWORD" >/dev/null
  ctl user create --email root@test.io --username root --password "$PASSWORD" --system-admin >/dev/null
  ctl team users add test tester root >/dev/null
  TOKEN=$(PASSWORD="$PASSWORD" API="http://localhost:$MM_PORT/api/v4" python3 - <<'PY'
import json, os, urllib.request as r
api, head = os.environ["API"], {"Content-Type": "application/json"}
def call(path, body):
    resp = r.urlopen(r.Request(api + path, json.dumps(body).encode(), head))
    return resp.headers, json.loads(resp.read())
h, _ = call("/users/login", {"login_id": "root", "password": os.environ["PASSWORD"]})
head["Authorization"] = "Bearer " + h["Token"]
bot = call("/bots", {"username": "templatebot", "display_name": "Бот-шаблон"})[1]["user_id"]
print(call(f"/users/{bot}/tokens", {"description": "live"})[1]["token"])
PY
)
  ctl team users add test templatebot >/dev/null
  # template-test — общий канал для проверок; bot-only — публичный канал, где есть бот, но
  # нет тестера: в него форма не должна давать писать от имени бота.
  ctl channel create --team test --name template-test --display-name "Template test" >/dev/null
  ctl channel users add test:template-test tester templatebot >/dev/null
  ctl channel create --team test --name bot-only --display-name "Bot only" >/dev/null
  ctl channel users add test:bot-only templatebot >/dev/null
  tar -C "$SRC" --exclude .git --exclude .venv --exclude .env --exclude data \
    --exclude '*.db' --exclude '*.db.lock' --exclude __pycache__ -cf - . | tar -C "$DIR/bot" -xf -
  umask 077
  cat > "$DIR/bot/.env" <<ENV
URL=localhost
MM_SCHEME=http
MM_PORT=$MM_PORT
BOT_TOKEN=$TOKEN
BOT_USERNAME=templatebot
DB_PATH=$DIR/bot/data/bot.db
BOT_PUBLIC_URL=http://host.docker.internal:$BOT_PORT
BUTTON_PORT=$BOT_PORT
BOT_HOST_PORT=
BUTTON_SECRET=$(openssl rand -hex 24)
SCHEDULER_TICK_SEC=2
ENV
  printf '{"url": "http://localhost:%s", "password": "%s", "bot_port": %s}' \
    $MM_PORT "$PASSWORD" $BOT_PORT > "$DIR/live.json"
  echo "Стенд готов: $DIR. Дальше: LIVE_DIR=$DIR .venv/bin/python tests/live_run.py"
}
"${1:?up или down}"
