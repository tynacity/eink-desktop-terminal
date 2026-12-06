"""Resolve personal schedule rules into dated, independently addressable occurrences."""

from calendar import monthrange
from datetime import date, datetime, time, timedelta

from agenda.timetable import CAMPUS_TIME


def local_time(moment):
    return (moment.astimezone(CAMPUS_TIME) if moment.tzinfo else moment).replace(tzinfo=None)


def occurrence_key(item):
    return item["start"], item.get("series_id", item["id"]), item.get("number", 0)


def _make(series, number, day):
    first = datetime.fromisoformat(series["start"])
    start = datetime.combine(day, first.time())
    end = datetime.fromisoformat(series["end"]) - first + start if series["end"] else None
    completed = series["completed"].get(number)
    title = f"D{number} · {series['title']}" if series["repeat"] == "progress" else series["title"]
    return {"id": f"{series['id']}/{number}", "series_id": series["id"], "number": number,
            "repeat": series["repeat"], "steps": series["steps"], "remind": series["remind"],
            "base_title": series["title"], "series_start": series["start"], "series_end": series["end"],
            "title": title, "kind": series["kind"], "place": series["place"],
            "done": completed is not None, "completed_at": completed,
            "start": start.isoformat(timespec="minutes"), "end": end.isoformat(timespec="minutes") if end else None}


def progress_items(series):
    day = date.fromisoformat(series["start"][:10])
    for number in range(1, series["steps"] + 1):
        yield _make(series, number, day)
        completed = series["completed"].get(number)
        if completed is None or number == series["steps"]:
            break
        day = max(day, date.fromisoformat(completed[:10])) + timedelta(days=1)


def _month_index(series, day):
    first = date.fromisoformat(series["start"][:10])
    return 1 + 12 * (day.year - first.year) + day.month - first.month


def monthly_item(series, number):
    first = date.fromisoformat(series["start"][:10])
    year, month = divmod(first.year * 12 + first.month - 1 + number - 1, 12)
    if number < 1 or year > 9999:
        return None
    month += 1
    day = date(year, month, min(first.day, monthrange(year, month)[1]))
    return _make(series, number, day)


def latest_month(series, moment):
    day = moment.date()
    number = max(1, _month_index(series, day))
    item = monthly_item(series, number)
    return number if item["start"] <= moment.isoformat(timespec="minutes") else number - 1


def agenda_items(events, moment):
    """List one-off events, actual steps, and the latest and next monthly dates."""
    local = local_time(moment)
    result = []
    for item in events:
        if "completed" not in item:  # A one-off event or an already resolved occurrence.
            result.append(item)
        elif item["repeat"] == "progress":
            result.extend(progress_items(item))
        else:
            latest = latest_month(item, local)
            upcoming = latest + 1
            while upcoming in item["completed"]:
                upcoming += 1
            numbers = set(item["completed"]) | {latest, upcoming}
            for number in numbers:
                occurrence = monthly_item(item, number)
                if occurrence:
                    result.append(occurrence)
    return sorted(result, key=occurrence_key)


def items_on(events, day, today):
    midnight = datetime.combine(day, time.min)
    result = []
    for series in events:
        if "completed" not in series:
            candidates = (series,)
        elif series["repeat"] == "progress":
            candidates = progress_items(series)
        else:
            duration = (datetime.fromisoformat(series["end"]) - datetime.fromisoformat(series["start"])
                        if series["end"] else timedelta())
            oldest = max(date.min.toordinal(), day.toordinal() - duration.days - 1)
            first = max(1, _month_index(series, date.fromordinal(oldest)))
            last = _month_index(series, day)
            candidates = (monthly_item(series, n) for n in range(first, last + 1))
        for item in candidates:
            start = datetime.fromisoformat(item["start"])
            carries = item.get("repeat") == "progress" and not item["done"] and start < midnight and day == today
            completed = item.get("completed_at")
            finished_today = item.get("repeat") == "progress" and completed and completed[:10] == day.isoformat()
            if (start.date() == day or carries or finished_today or
                    (item["end"] and start < midnight < datetime.fromisoformat(item["end"]))):
                result.append(item)
    return sorted(result, key=occurrence_key)


def due_reminders(events, moment):
    local = local_time(moment)
    day = local.date().isoformat()
    stamp = local.isoformat(timespec="minutes")
    for series in events:
        if not series.get("remind"):
            continue
        if "repeat" not in series:
            if not series["done"] and series["start"] <= stamp and series.get("notified_at") != series["start"]:
                yield series, series["start"][:10]
            continue
        if series["repeat"] == "progress":
            current = next((item for item in progress_items(series) if not item["done"]), None)
            if current is None or stamp[11:] < series["start"][11:]:
                continue
            reminder_day = day
        else:
            current = monthly_item(series, latest_month(series, local))
            if current is None or current["done"]:
                continue
            reminder_day = current["start"][:10]
        previous = series["notified"].get(current["number"])
        if current["start"] <= stamp and (previous is None or previous < reminder_day):
            yield current, reminder_day
