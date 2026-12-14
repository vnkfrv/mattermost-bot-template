"""
Живая проверка: настоящий Mattermost и настоящий запущенный бот. Скрипт ведёт себя как
клиент пользователя: пишет боту, нажимает кнопки, отправляет модалки.

В run_all.sh не входит: нужен запущенный бот и сервер. Настройки из окружения:
    LIVE_URL       адрес сервера, по умолчанию http://localhost:8067
    LIVE_USER      логин тестового пользователя
    LIVE_PASSWORD  его пароль
    LIVE_ADMIN_USER, LIVE_ADMIN_PASSWORD  системный админ, нужен для части проверок этапа 2
    LIVE_BOT       username бота, по умолчанию templatebot
    LIVE_CHANNEL   канал для проверки, по умолчанию template-test
"""

import json
import os
import queue
import sys
import threading
import time

import requests
from websockets.sync.client import connect

URL = os.environ.get("LIVE_URL", "http://localhost:8067").rstrip("/")
BOT = os.environ.get("LIVE_BOT", "templatebot")
CHANNEL = os.environ.get("LIVE_CHANNEL", "template-test")

passed = 0
failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {name}", flush=True)
    else:
        failed += 1
        print(f"  ✗ {name} {detail}", flush=True)


def finish():
    print(f"\nИтого: {passed} ✓, {failed} ✗")
    sys.exit(1 if failed else 0)


class Tester:
    def __init__(self, login=None, password=None):
        response = requests.post(f"{URL}/api/v4/users/login", timeout=15,
                                 json={"login_id": login or os.environ["LIVE_USER"],
                                       "password": password or os.environ["LIVE_PASSWORD"]})
        response.raise_for_status()
        self.token = response.headers["Token"]
        self.user = response.json()
        self.bot_id = self.api("GET", f"/users/username/{BOT}").json()["id"]
        self.team = self.api("GET", "/users/me/teams").json()[0]
        self.dm_id = self.api("POST", "/channels/direct", json=[self.user["id"], self.bot_id]).json()["id"]
        self.channel_id = self.api("GET", f"/teams/{self.team['id']}/channels/name/{CHANNEL}").json()["id"]
        self.dialogs: queue.Queue = queue.Queue()
        self.ephemerals: queue.Queue = queue.Queue()
        threading.Thread(target=self._listen, daemon=True).start()
        time.sleep(1)  # дать websocket подключиться

    def api(self, method, path, **kwargs):
        return requests.request(method, f"{URL}/api/v4{path}", timeout=20,
                                headers={"Authorization": f"Bearer {self.token}"}, **kwargs)

    def _listen(self):
        """События пользователя: сервер открывает модалку именно так."""
        ws_url = URL.replace("http", "ws", 1) + "/api/v4/websocket"
        with connect(ws_url) as ws:
            ws.send(json.dumps({"seq": 1, "action": "authentication_challenge", "data": {"token": self.token}}))
            for raw in ws:
                event = json.loads(raw)
                if event.get("event") == "open_dialog":
                    self.dialogs.put(json.loads(event["data"]["dialog"]))
                elif event.get("event") == "ephemeral_message":
                    self.ephemerals.put(json.loads(event["data"]["post"]))

    def say(self, channel_id, message, root_id="", file_ids=None):
        """Сообщение от пользователя; возвращает созданный пост."""
        body = {"channel_id": channel_id, "message": message}
        if root_id:
            body["root_id"] = root_id
        if file_ids:
            body["file_ids"] = file_ids
        response = self.api("POST", "/posts", json=body)
        response.raise_for_status()
        return response.json()

    def upload(self, channel_id, name, content):
        """Загрузить файл, как клиент; возвращает его id."""
        response = self.api("POST", "/files", data={"channel_id": channel_id}, files={"files": (name, content)})
        response.raise_for_status()
        return response.json()["file_infos"][0]["id"]

    def download(self, file_id):
        return self.api("GET", f"/files/{file_id}").content

    def post_files(self, post):
        """Файлы поста: [{name, id, size, ...}]."""
        return (post.get("metadata") or {}).get("files") or []

    def bot_posts(self, channel_id, since):
        """Посты бота в канале, созданные не раньше since (мс), от старых к новым."""
        data = self.api("GET", f"/channels/{channel_id}/posts", params={"since": since - 1}).json()
        posts = [p for p in data.get("posts", {}).values()
                 if p["user_id"] == self.bot_id and p["create_at"] >= since and not p.get("delete_at")]
        return sorted(posts, key=lambda p: p["create_at"])

    def wait_reply(self, channel_id, since, count=1, timeout=8):
        """Ждёт count новых постов бота; возвращает то, что пришло."""
        deadline = time.time() + timeout
        posts = []
        while time.time() < deadline:
            posts = self.bot_posts(channel_id, since)
            if len(posts) >= count:
                return posts
            time.sleep(0.2)
        return posts

    def ask(self, channel_id, message, root_id="", count=1, file_ids=None):
        """Написать и дождаться ответа: (пост пользователя, посты бота)."""
        post = self.say(channel_id, message, root_id, file_ids)
        return post, self.wait_reply(channel_id, post["create_at"], count)

    def silence(self, channel_id, since, seconds=2):
        time.sleep(seconds)
        return self.bot_posts(channel_id, since) == []

    def click(self, post, label, selected=None):
        """Нажать кнопку с надписью label, как клиент; selected — значение для select.
        Возвращает ответ сервера."""
        for attachment in post["props"]["attachments"]:
            for action in attachment.get("actions", []):
                if action["name"] == label:
                    body = {"selected_option": selected} if selected else {}
                    return self.api("POST", f"/posts/{post['id']}/actions/{action['id']}", json=body)
        raise AssertionError(f"Нет кнопки {label!r}")

    def post(self, post_id):
        return self.api("GET", f"/posts/{post_id}").json()

    def next_dialog(self, timeout=5):
        try:
            return self.dialogs.get(timeout=timeout)
        except queue.Empty:
            return None

    def next_ephemeral(self, timeout=5):
        try:
            return self.ephemerals.get(timeout=timeout)
        except queue.Empty:
            return None

    def submit(self, dialog, channel_id, submission):
        """Отправить модалку, как клиент. Возвращает ответ сервера."""
        return self.api("POST", "/actions/dialogs/submit", json={
            "url": dialog["url"], "callback_id": dialog["dialog"]["callback_id"],
            "state": dialog["dialog"]["state"], "user_id": self.user["id"], "channel_id": channel_id,
            "team_id": self.team["id"], "submission": submission, "cancelled": False,
        })


def now_ms():
    return int(time.time() * 1000)


def button_labels(post):
    return [a["name"] for att in post["props"]["attachments"] for a in att.get("actions", [])]
