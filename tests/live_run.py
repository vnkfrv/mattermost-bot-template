"""Живая проверка бота-шаблона на одноразовом Mattermost (поднимает tests/live_stand.sh up).
Бот запускается процессом из копии папки на стенде, затем по очереди идут сценарии
live_stage1–3 (с перезапуском бота посреди анкеты) и live_review.
Запуск: LIVE_DIR=<папка стенда> .venv/bin/python tests/live_run.py [сценарии…]"""

import json
import os
import re
import signal
import subprocess
import sys
import time

import requests

DIR = os.environ["LIVE_DIR"]
CFG = json.load(open(os.path.join(DIR, "live.json")))
BOT_DIR = os.path.join(DIR, "bot")
LOG = os.path.join(DIR, "bot.log")
TESTS = os.path.dirname(os.path.abspath(__file__))
ENV = {**os.environ, "LIVE_URL": CFG["url"], "LIVE_USER": "tester", "LIVE_PASSWORD": CFG["password"],
       "LIVE_ADMIN_USER": "root", "LIVE_ADMIN_PASSWORD": CFG["password"], "LIVE_BOT": "templatebot",
       "LIVE_CHANNEL": "template-test"}


def start_bot():
    log = open(LOG, "a")
    proc = subprocess.Popen([sys.executable, "main.py"], cwd=BOT_DIR, stdout=log, stderr=subprocess.STDOUT)
    for _ in range(60):
        time.sleep(0.5)
        if proc.poll() is not None:
            sys.exit(f"Бот не запустился, лог: {LOG}")
        try:
            if requests.get(f"http://localhost:{CFG['bot_port']}/health", timeout=1).ok:
                time.sleep(2)  # websocket подключается после HTTP
                return proc
        except requests.RequestException:
            pass
    proc.kill()
    sys.exit(f"Бот не ответил на /health, лог: {LOG}")


def stop_bot(proc):
    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
    return proc.returncode


def run(script, *args):
    print(f"\n══ {script} {' '.join(args)}", flush=True)
    out = subprocess.run([sys.executable, os.path.join(TESTS, script), *args], env=ENV, cwd=TESTS,
                         capture_output=True, text=True)
    print(out.stdout + out.stderr, end="", flush=True)
    m = re.findall(r"Итого: (\d+) ✓, (\d+) ✗", out.stdout)
    return (int(m[-1][0]), int(m[-1][1])) if m else (0, 1)


def main():
    only = sys.argv[1:]
    total_ok = total_fail = 0
    bot = start_bot()
    try:
        plan = [("live_stage1.py",), ("live_stage2.py",), ("live_stage3.py",), ("live_review.py",)]
        for step in plan:
            if only and step[0] not in only:
                continue
            ok, fail = run(*step)
            total_ok, total_fail = total_ok + ok, total_fail + fail
        if not only or "restart" in only:
            ok, fail = run("live_stage3.py", "restart-begin")
            code = stop_bot(bot)
            print(f"  бот остановлен, код выхода {code}")
            bot = start_bot()
            ok2, fail2 = run("live_stage3.py", "restart-end")
            total_ok, total_fail = total_ok + ok + ok2, total_fail + fail + fail2 + (code != 0)
    finally:
        stop_bot(bot)
    print(f"\nВсего: {total_ok} ✓, {total_fail} ✗")
    sys.exit(1 if total_fail else 0)


if __name__ == "__main__":
    main()
