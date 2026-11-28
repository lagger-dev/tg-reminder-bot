import asyncio
import html
import json
import logging
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from reminder_parser import ParseError, parse

BASE = Path(__file__).parent
CONFIG_FILE = BASE / "config.json"
DB_FILE = BASE / "reminders.db"

MAX_ACTIVE = 50
CHECK_EVERY = 15  # секунд

HELP = (
    "Я напоминаю о делах. Просто напиши, когда и о чём:\n\n"
    "• <code>напомни через 2 часа позвонить маме</code>\n"
    "• <code>напомни завтра в 10:00 сдать отчёт</code>\n"
    "• <code>напомни 25.12 в 18:30 купить подарок</code>\n"
    "• <code>напомни в пятницу в 9 утра написать клиенту</code>\n"
    "• <code>напомни каждый день в 8:00 выпить таблетки</code>\n\n"
    "Команды:\n"
    "/list список напоминаний\n"
    "/del 3 удалить напоминание №3\n"
    "/tz часовой пояс (сейчас: <b>{tz}</b>)"
)


def load_config():
    cfg = {}
    if CONFIG_FILE.exists():
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    token = os.getenv("BOT_TOKEN") or str(cfg.get("token", ""))
    if ":" not in token or "ВСТАВЬ" in token:
        sys.exit("ОШИБКА: не указан токен. Впиши его в config.json или в переменную BOT_TOKEN.")
    tz_name = cfg.get("timezone", "Europe/Moscow")
    try:
        ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        sys.exit(f"ОШИБКА: неизвестный часовой пояс {tz_name} в config.json.")
    return {"token": token, "timezone": tz_name}


CFG = load_config()


def q(sql, params=(), one=False, many=False):
    conn = sqlite3.connect(DB_FILE)
    try:
        conn.row_factory = sqlite3.Row
        cur = conn.execute(sql, params)
        conn.commit()
        if one:
            return cur.fetchone()
        if many:
            return cur.fetchall()
        return cur.lastrowid
    finally:
        conn.close()


def init_db():
    conn = sqlite3.connect(DB_FILE)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                tz TEXT
            );
            CREATE TABLE IF NOT EXISTS reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                chat_id INTEGER,
                text TEXT,
                due_ts INTEGER,
                repeat TEXT,
                created_ts INTEGER,
                done INTEGER DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_due ON reminders (done, due_ts);
            """
        )
        conn.commit()
    finally:
        conn.close()


def get_tz(user_id):
    row = q("SELECT tz FROM users WHERE user_id=?", (user_id,), one=True)
    name = row["tz"] if row and row["tz"] else CFG["timezone"]
    try:
        return ZoneInfo(name), name
    except ZoneInfoNotFoundError:
        return ZoneInfo(CFG["timezone"]), CFG["timezone"]


def fmt_due(ts, tz):
    due = datetime.fromtimestamp(ts, tz)
    today = datetime.now(tz).date()
    clock = due.strftime("%H:%M")
    if due.date() == today:
        return f"сегодня в {clock}"
    if due.date() == today + timedelta(days=1):
        return f"завтра в {clock}"
    return due.strftime("%d.%m.%Y в ") + clock


def kb(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


def btn(text, data):
    return InlineKeyboardButton(text=text, callback_data=data)


router = Router()
router.message.filter(F.chat.type == "private")


@router.message(CommandStart())
@router.message(Command("help"))
async def start(m: Message):
    _, name = get_tz(m.from_user.id)
    await m.answer(HELP.format(tz=name))


@router.message(Command("tz"))
async def set_tz(m: Message, command: CommandObject):
    tz, name = get_tz(m.from_user.id)
    if not command.args:
        now = datetime.now(tz).strftime("%d.%m.%Y %H:%M")
        await m.answer(
            f"Твой часовой пояс: <b>{name}</b>, сейчас там {now}.\n\n"
            "Чтобы поменять, напиши например:\n"
            "<code>/tz Europe/Moscow</code>\n"
            "<code>/tz Europe/Kyiv</code>\n"
            "<code>/tz Asia/Yekaterinburg</code>\n"
            "<code>/tz Asia/Almaty</code>"
        )
        return
    new_name = command.args.strip()
    try:
        new_tz = ZoneInfo(new_name)
    except (ZoneInfoNotFoundError, ValueError):
        await m.answer("Не знаю такой часовой пояс. Формат такой: Europe/Moscow")
        return
    q(
        "INSERT INTO users (user_id, tz) VALUES (?, ?) "
        "ON CONFLICT(user_id) DO UPDATE SET tz=excluded.tz",
        (m.from_user.id, new_name),
    )
    now = datetime.now(new_tz).strftime("%d.%m.%Y %H:%M")
    await m.answer(f"Готово, часовой пояс: <b>{new_name}</b>. Сейчас там {now}.")


@router.message(Command("list"))
async def list_reminders(m: Message):
    tz, _ = get_tz(m.from_user.id)
    rows = q(
        "SELECT * FROM reminders WHERE user_id=? AND done=0 ORDER BY due_ts LIMIT 30",
        (m.from_user.id,),
        many=True,
    )
    if not rows:
        await m.answer("Активных напоминаний нет. Напиши, например: напомни через час выпить воды")
        return
    lines = []
    buttons = []
    for r in rows:
        mark = " 🔁" if r["repeat"] else ""
        lines.append(f"<b>#{r['id']}</b> {fmt_due(r['due_ts'], tz)}{mark}\n{html.escape(r['text'])}")
        buttons.append([btn(f"Удалить #{r['id']}", f"del:{r['id']}")])
    await m.answer("\n\n".join(lines), reply_markup=kb(buttons))


@router.message(Command("del"))
async def delete_cmd(m: Message, command: CommandObject):
    arg = (command.args or "").strip().lstrip("#")
    if not arg.isdigit():
        await m.answer("Напиши номер напоминания: /del 3 (номера видны в /list)")
        return
    n = remove(int(arg), m.from_user.id)
    await m.answer("Удалено ✅" if n else "Такого напоминания нет")


def remove(reminder_id, user_id):
    row = q(
        "SELECT id FROM reminders WHERE id=? AND user_id=? AND done=0",
        (reminder_id, user_id),
        one=True,
    )
    if not row:
        return 0
    q("UPDATE reminders SET done=1 WHERE id=?", (reminder_id,))
    return 1


@router.callback_query(F.data.startswith("del:"))
async def delete_btn(c: CallbackQuery):
    n = remove(int(c.data.split(":", 1)[1]), c.from_user.id)
    await c.answer("Удалено" if n else "Уже удалено")
    if n and c.message:
        try:
            await c.message.edit_text("Напоминание отменено ✅")
        except TelegramBadRequest:
            pass


@router.callback_query(F.data.startswith("snz:"))
async def snooze(c: CallbackQuery):
    _, rid, minutes = c.data.split(":")
    r = q("SELECT * FROM reminders WHERE id=? AND user_id=?", (int(rid), c.from_user.id), one=True)
    if not r:
        await c.answer("Напоминание не найдено", show_alert=True)
        return
    due = int(time.time()) + int(minutes) * 60
    q(
        "INSERT INTO reminders (user_id, chat_id, text, due_ts, repeat, created_ts) "
        "VALUES (?, ?, ?, ?, NULL, ?)",
        (r["user_id"], r["chat_id"], r["text"], due, int(time.time())),
    )
    tz, _ = get_tz(c.from_user.id)
    await c.answer("Отложено")
    if c.message:
        try:
            await c.message.edit_reply_markup(reply_markup=None)
        except TelegramBadRequest:
            pass
        await c.message.answer(f"Хорошо, напомню {fmt_due(due, tz)} 😉")


@router.message(F.text & ~F.text.startswith("/"))
async def new_reminder(m: Message):
    tz, _ = get_tz(m.from_user.id)
    try:
        result = parse(m.text, tz)
    except ParseError as e:
        await m.answer(html.escape(str(e)))
        return

    active = q(
        "SELECT COUNT(*) AS n FROM reminders WHERE user_id=? AND done=0",
        (m.from_user.id,),
        one=True,
    )["n"]
    if active >= MAX_ACTIVE:
        await m.answer(f"Слишком много активных напоминаний (максимум {MAX_ACTIVE}). Удали ненужные через /list")
        return

    rid = q(
        "INSERT INTO reminders (user_id, chat_id, text, due_ts, repeat, created_ts) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            m.from_user.id,
            m.chat.id,
            result.text,
            int(result.due.timestamp()),
            result.repeat,
            int(time.time()),
        ),
    )
    when = fmt_due(int(result.due.timestamp()), tz)
    extra = ""
    if result.repeat == "daily":
        extra = "\nПовторяется каждый день 🔁"
    elif result.repeat == "weekly":
        extra = "\nПовторяется каждую неделю 🔁"
    await m.answer(
        f"✅ Напомню {when}\n<b>{html.escape(result.text)}</b>{extra}",
        reply_markup=kb([[btn("Отменить", f"del:{rid}")]]),
    )


@router.message()
async def other(m: Message):
    await m.answer("Не понял. Напиши, например: напомни через час выпить воды, или нажми /help")


async def fire(bot: Bot, r):
    """Отправляет одно напоминание. Возвращает True, если его можно считать выполненным."""
    snooze_kb = kb(
        [
            [
                btn("+10 минут", f"snz:{r['id']}:10"),
                btn("+1 час", f"snz:{r['id']}:60"),
                btn("Завтра", f"snz:{r['id']}:1440"),
            ]
        ]
    )
    try:
        await bot.send_message(
            r["chat_id"],
            f"⏰ <b>Напоминание</b>\n{html.escape(r['text'])}",
            reply_markup=snooze_kb,
        )
        return True
    except (TelegramForbiddenError, TelegramBadRequest) as e:
        logging.warning("Не доставить напоминание #%s (%s), закрываю", r["id"], e)
        return True
    except Exception as e:
        logging.warning("Ошибка при отправке #%s: %s, попробую позже", r["id"], e)
        return False


async def tick(bot: Bot):
    rows = q(
        "SELECT * FROM reminders WHERE done=0 AND due_ts<=? ORDER BY due_ts LIMIT 50",
        (int(time.time()),),
        many=True,
    )
    for r in rows:
        if not await fire(bot, r):
            continue
        if r["repeat"]:
            tz, _ = get_tz(r["user_id"])
            local = datetime.fromtimestamp(r["due_ts"], tz)
            step = timedelta(days=1 if r["repeat"] == "daily" else 7)
            while local.timestamp() <= time.time():
                local += step
            q("UPDATE reminders SET due_ts=? WHERE id=?", (int(local.timestamp()), r["id"]))
        else:
            q("UPDATE reminders SET done=1 WHERE id=?", (r["id"],))


async def scheduler(bot: Bot):
    while True:
        try:
            await tick(bot)
        except Exception:
            logging.exception("Ошибка в планировщике")
        await asyncio.sleep(CHECK_EVERY)


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    init_db()
    bot = Bot(token=CFG["token"], default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_router(router)
    await bot.set_my_commands(
        [
            BotCommand(command="list", description="Мои напоминания"),
            BotCommand(command="del", description="Удалить напоминание по номеру"),
            BotCommand(command="tz", description="Часовой пояс"),
            BotCommand(command="help", description="Как пользоваться"),
        ]
    )
    task = asyncio.create_task(scheduler(bot))
    logging.info("Бот запущен")
    try:
        await dp.start_polling(bot)
    finally:
        task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
