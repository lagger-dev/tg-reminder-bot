"""Разбор фраз на русском: когда напомнить и о чём.

Примеры:
    напомни через 2 часа позвонить маме
    напомни завтра в 10:00 сдать отчёт
    напомни 25.12 в 18:30 купить подарок
    напомни в пятницу в 9 утра написать клиенту
    напомни каждый день в 8:00 выпить таблетки
"""
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


class ParseError(Exception):
    """Понятная пользователю ошибка разбора."""


@dataclass
class Parsed:
    due: datetime
    text: str
    repeat: str | None  # None, "daily" или "weekly"


UNIT = r"(?:сек\w*|мин\w*|час\w*|ч(?![а-яё])|д[нея]\w*|нед\w*)"
REL_DIGITS = re.compile(rf"через\s+((?:\d+\s*{UNIT}\s*(?:и\s+)?)+)")
PAIR = re.compile(rf"(\d+)\s*({UNIT})")
REL_WORDS = re.compile(
    r"через\s+(полчаса|полтора\s+часа|пару\s+минут|пару\s+часов|час|минуту|минутку|день|неделю)(?![а-яё])"
)
REL_MAP = {
    "полчаса": 1800,
    "полтора часа": 5400,
    "пару минут": 120,
    "пару часов": 7200,
    "час": 3600,
    "минуту": 60,
    "минутку": 60,
    "день": 86400,
    "неделю": 604800,
}

TIME_RE = re.compile(
    r"(?<![а-яё])(?:в|к)\s+(\d{1,2})(?:[:.](\d{2}))?(?:\s*час(?:а|ов)?)?(?:\s*(утра|дня|вечера|ночи))?(?![\d:.])"
)
DATE_NUM = re.compile(r"(?<![\d.])(?:(?:в|на|к|до)\s+)?(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?(?![\d.:])")
MONTHS = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6,
    "июля": 7, "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}
DATE_TXT = re.compile(rf"(?<![\d])(?:(?:в|на|к|до)\s+)?(\d{{1,2}})\s+({'|'.join(MONTHS)})(?![а-яё])")
DAY_WORDS = re.compile(r"(?<![а-яё])(сегодня|завтра|послезавтра)(?![а-яё])")
WD = r"(понедельник|вторник|сред[ауы]|четверг|пятниц[ауы]|суббот[ауы]|воскресень[ея])"
WEEKDAY_ON = re.compile(rf"(?<![а-яё])(?:в|во)\s+{WD}(?![а-яё])")
EVERY_DAY = re.compile(r"(?<![а-яё])(?:каждый\s+день|ежедневно)(?![а-яё])")
EVERY_WEEKDAY = re.compile(rf"(?<![а-яё])кажд(?:ый|ую|ое)\s+{WD}(?![а-яё])")
EVERY_WEEK = re.compile(r"(?<![а-яё])каждую\s+неделю(?![а-яё])")
LEAD = re.compile(r"^\s*напомн\w*\s*(?:мне\s+)?(?:(?:о\s+том,?\s+)?что\s+|чтобы\s+)?", re.IGNORECASE)

WEEKDAY_STEMS = ["понедельник", "вторник", "сред", "четверг", "пятниц", "суббот", "воскресен"]


def unit_seconds(unit):
    if unit.startswith("сек"):
        return 1
    if unit.startswith("мин"):
        return 60
    if unit.startswith("ч"):
        return 3600
    if unit.startswith("д"):
        return 86400
    return 604800  # неделя


def weekday_index(word):
    for i, stem in enumerate(WEEKDAY_STEMS):
        if word.startswith(stem):
            return i
    return 0


def read_time(low, spans):
    """Ищет «в 10», «в 18:30», «в 8 вечера». Возвращает (час, минута) или None."""
    for m in TIME_RE.finditer(low):
        hour = int(m.group(1))
        minute = int(m.group(2) or 0)
        part = m.group(3)
        if minute > 59 or hour > 24:
            continue
        if part in ("вечера", "дня") and hour < 12:
            hour += 12
        elif part == "ночи" and hour == 12:
            hour = 0
        if hour > 23:
            continue
        spans.append(m.span())
        return hour, minute
    return None


def clean_text(text, spans):
    for start, end in sorted(spans, reverse=True):
        text = text[:start] + " " + text[end:]
    text = re.sub(r"\s+", " ", text).strip()
    text = LEAD.sub("", text)
    text = re.sub(r"^[\s,.:;\-]+|[\s,.:;\-]+$", "", text)
    return text


def parse(text, tz: ZoneInfo, now: datetime | None = None, default_hour: int = 9) -> Parsed:
    now = now or datetime.now(tz)
    work = text.strip()
    low = work.lower()
    spans = []
    repeat = None
    due = None

    m = REL_DIGITS.search(low)
    if m:
        total = sum(int(n) * unit_seconds(u) for n, u in PAIR.findall(m.group(1)))
        if total <= 0:
            raise ParseError("Время должно быть больше нуля.")
        due = now + timedelta(seconds=total)
        spans.append(m.span())
    else:
        m = REL_WORDS.search(low)
        if m:
            key = re.sub(r"\s+", " ", m.group(1))
            due = now + timedelta(seconds=REL_MAP[key])
            spans.append(m.span())

    if due is None:
        weekday = None
        date = None

        m = EVERY_DAY.search(low)
        if m:
            repeat = "daily"
            spans.append(m.span())
        m = EVERY_WEEKDAY.search(low)
        if m:
            repeat = "weekly"
            weekday = weekday_index(m.group(1))
            spans.append(m.span())
        m = EVERY_WEEK.search(low)
        if m:
            repeat = "weekly"
            date = (now + timedelta(days=7)).date()
            spans.append(m.span())

        if date is None and weekday is None:
            m = DAY_WORDS.search(low)
            if m:
                shift = {"сегодня": 0, "завтра": 1, "послезавтра": 2}[m.group(1)]
                date = (now + timedelta(days=shift)).date()
                spans.append(m.span())
        if date is None and weekday is None:
            m = WEEKDAY_ON.search(low)
            if m:
                weekday = weekday_index(m.group(1))
                spans.append(m.span())

        clock = read_time(low, spans)

        if date is None and weekday is None:
            m = DATE_TXT.search(low)
            try:
                if m:
                    day, month = int(m.group(1)), MONTHS[m.group(2)]
                    year = now.year
                    candidate = datetime(year, month, day, tzinfo=tz)
                    if candidate.date() < now.date():
                        year += 1
                    date = datetime(year, month, day).date()
                    spans.append(m.span())
                else:
                    m = DATE_NUM.search(low)
                    if m:
                        day, month = int(m.group(1)), int(m.group(2))
                        if m.group(3):
                            year = int(m.group(3))
                            year = year + 2000 if year < 100 else year
                        else:
                            year = now.year
                            if datetime(year, month, day).date() < now.date():
                                year += 1
                        date = datetime(year, month, day).date()
                        spans.append(m.span())
            except ValueError:
                raise ParseError("Такой даты не существует.")

        if date is None and weekday is None and clock is None and repeat is None:
            raise ParseError(
                "Не понял, когда напомнить. Примеры:\n"
                "• через 2 часа позвонить маме\n"
                "• завтра в 10:00 сдать отчёт\n"
                "• 25.12 в 18:30 купить подарок"
            )

        hour, minute = clock if clock else (default_hour, 0)

        if date is not None:
            due = datetime(date.year, date.month, date.day, hour, minute, tzinfo=tz)
        elif weekday is not None:
            ahead = (weekday - now.weekday()) % 7
            d = (now + timedelta(days=ahead)).date()
            due = datetime(d.year, d.month, d.day, hour, minute, tzinfo=tz)
            if due <= now:
                due += timedelta(days=7)
        else:
            d = now.date()
            due = datetime(d.year, d.month, d.day, hour, minute, tzinfo=tz)
            if due <= now:
                due += timedelta(days=1)

    if due <= now:
        raise ParseError("Это время уже прошло. Укажи время в будущем.")
    if due > now + timedelta(days=365 * 5):
        raise ParseError("Слишком далеко, максимум 5 лет вперёд.")

    body = clean_text(work, spans)
    if not body:
        raise ParseError("Напиши, о чём напомнить. Например: через 2 часа позвонить маме")
    return Parsed(due=due, text=body[:500], repeat=repeat)
