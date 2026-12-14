"""Общее для автотестов: окружение, поддельный Mattermost, сообщения и нажатия."""

import asyncio
import json
import os
import sys
import tempfile
from types import SimpleNamespace

TMP = tempfile.mkdtemp(prefix="template_smoke_")
os.environ.update({
    "URL": "mm.example.local",
    "BOT_TOKEN": "tok",
    "BOT_USERNAME": "TemplateBot",
    "MM_SCHEME": "https",
    "MM_PORT": "443",
    "BOT_PUBLIC_URL": "http://10.0.0.1:8089",
    "BOT_HOST_PORT": "8089",
    "BUTTON_SECRET": "s" * 32,
    "BUTTON_PORT": "18089",
    "DB_PATH": os.path.join(TMP, "data", "bot.db"),
    "MAGNIT_API_URL": "",
    "MAGNIT_API_KEY": "",
    "MAIL_SYSTEM": "",
})

import common  # noqa: E402
import db  # noqa: E402
import demos.messages  # noqa: E402
import demos.scenarios  # noqa: E402
import demos.widgets  # noqa: E402
import dispatch  # noqa: E402
import interactive  # noqa: E402
import main  # noqa: E402
import registry  # noqa: E402
import router  # noqa: E402

_results = {"passed": 0, "failed": 0}


def check(name, cond, detail=""):
    if cond:
        _results["passed"] += 1
        print(f"  ✓ {name}")
    else:
        _results["failed"] += 1
        print(f"  ✗ {name} {detail}")


class FakePosts:
    def __init__(self):
        self.created = []
        self.patched = []
        self.deleted = []
        self.ephemeral = []

    def create_post(self, options):
        self.created.append(options)
        return {"id": f"post{len(self.created)}", **options}

    def patch_post(self, post_id, options):
        self.patched.append((post_id, options))
        return {}

    def delete_post(self, post_id):
        self.deleted.append(post_id)

    def create_ephemeral_post(self, options):
        self.ephemeral.append(options)


class FakeUsers:
    def __init__(self):
        self.profile = {"username": "anna", "first_name": "Анна", "last_name": "Петрова"}

    def get_user(self, _user_id):
        return self.profile


class FakeReactions:
    def __init__(self):
        self.created = []

    def create_reaction(self, options):
        self.created.append(options)


class FakeDialogs:
    def __init__(self):
        self.opened = []
        self.fail = False

    def open_dialog(self, options):
        if self.fail:
            raise RuntimeError("сервер не открыл форму")
        self.opened.append(options)


class FakeFiles:
    def __init__(self):
        self.meta = {}
        self.content = {}
        self.uploaded = []
        self.downloaded = []
        self.fail_upload = False

    def add(self, file_id, content, name="photo.jpg", mime="image/jpeg", size=None):
        self.meta[file_id] = {"id": file_id, "name": name, "extension": name.rsplit(".", 1)[-1], "mime_type": mime,
                              "size": len(content) if size is None else size}
        self.content[file_id] = content

    def get_file_metadata(self, file_id):
        return self.meta[file_id]

    def get_file(self, file_id):
        self.downloaded.append(file_id)
        return self.content[file_id]

    def upload_file(self, channel_id, files):
        if self.fail_upload:
            raise RuntimeError("сервер не принял файл")
        name, data = files["files"]
        self.uploaded.append((channel_id, name, data))
        return {"file_infos": [{"id": f"up{len(self.uploaded)}"}]}


class FakeDriver:
    def __init__(self):
        self.reset()

    def reset(self):
        self.posts = FakePosts()
        self.users = FakeUsers()
        self.reactions = FakeReactions()
        self.integration_actions = FakeDialogs()
        self.files = FakeFiles()


fake = FakeDriver()
for _module in (common, interactive, demos.messages, demos.widgets):
    _module.driver = fake


def reset():
    fake.reset()
    router._waiting.clear()
    dispatch._used_states.clear()  # отправленные формы: каждый тест открывает свои
    demos.widgets._answered.clear()
    demos.scenarios._quizzes.clear()


async def _no_sleep(_seconds):
    await asyncio.sleep(0)


demos.messages.asyncio = SimpleNamespace(sleep=_no_sleep)
interactive.LOST_RESPONSE_CHECK_SEC = 0
common.set_bot_id("bot1")
router.register_actions()


async def settle():
    """Дождаться запущенных команд и обработки сообщений."""
    await asyncio.sleep(0)
    while router.background or main._message_tasks:
        await asyncio.wait({*router.background, *main._message_tasks})
        await asyncio.sleep(0)  # снять завершённые задачи: их done-колбэки идут отдельным шагом цикла


async def say(text, user_id="u1", channel_id="dm1", is_dm=True, root_id="", post_id="m1", files=()):
    post = {"id": post_id, "root_id": root_id, "file_ids": list(files)}
    await router.handle_message(post, user_id, "anna", text, channel_id, is_dm)
    await settle()


def sent():
    return [p["message"] for p in fake.posts.created]


def click(action_context, user_id="u1", channel_id="dm1", post_id="menu1", trigger_id="trig1"):
    return {"user_id": user_id, "user_name": "anna", "channel_id": channel_id, "post_id": post_id,
            "trigger_id": trigger_id, "context": dispatch.sign(action_context)}


def demo_click(cmd, dm="1", root="", **kwargs):
    return click({"action": registry.ACTION_DEMO, "cmd": cmd, "dm": dm, "root": root}, **kwargs)


def press(action, user_id="u1", channel_id="dm1", post_id="post1", trigger_id="trig1"):
    """Нажатие на кнопку, как его присылает Mattermost: контекст с кнопки как есть."""
    return {"user_id": user_id, "user_name": "anna", "channel_id": channel_id, "post_id": post_id,
            "trigger_id": trigger_id, "context": json.loads(json.dumps(action["integration"]["context"]))}


def post_actions(post):
    """Кнопки поста, из отправленного или из ответа update."""
    return [a for att in (post.get("props") or {}).get("attachments") or [] for a in att.get("actions", [])]


def run_suite(*tests):
    async def run():
        await db.connect()
        try:
            for test in tests:
                await test()
        finally:
            await db.close()

    asyncio.run(run())
    print(f"\nИтого: {_results['passed']} ✓, {_results['failed']} ✗")
    sys.exit(1 if _results["failed"] else 0)
