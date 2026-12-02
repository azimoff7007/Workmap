"""Parse an attendance report exported from Verifix (Excel .xlsx or .csv).

The exact column layout of the export is not fixed, so the parser:
  1. looks for a header row with a date column and arrival/departure columns
     ("Приход"/"Уход", "Вход"/"Выход", "Keldi"/"Ketdi", "In"/"Out", ...);
  2. otherwise (or for a raw log of punches) takes, for every date, the
     earliest time as arrival and the latest time as departure.

Result: {"YYYY-MM": {"<day>": {"keldi": "HH:MM", "ketdi": "HH:MM"}}}
"""
import csv
import datetime
import io
import re

DATE_HEADERS = ("дата", "date", "sana", "день", "kun")
IN_HEADERS = ("приход", "вход", "пришел", "пришёл", "начало", "keldi", "kirish",
              "check-in", "check in", "checkin", "arrival", "time in", "in time", "input")
OUT_HEADERS = ("уход", "выход", "ушел", "ушёл", "конец", "окончание", "ketdi", "chiqish",
               "check-out", "check out", "checkout", "departure", "time out", "out time", "output")
NAME_HEADERS = ("сотрудник", "фио", "ф.и.о", "имя", "работник", "employee", "xodim",
                "full name", "name", "ism")
# Header words that contain an in/out word but are NOT the actual punch time
EXCLUDE_HEADERS = ("опозд", "ранн", "план", "график", "смен", "норм", "отработ",
                   "переработ", "недоработ", "late", "early", "plan", "schedule",
                   "duration", "длител", "итого", "total")

DATE_RE = re.compile(r"(\d{1,4})[./-](\d{1,2})[./-](\d{1,4})")
TIME_RE = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?(?!\d)")


class ReportError(Exception):
    pass


class NeedEmployee(Exception):
    def __init__(self, employees):
        super().__init__("several employees in report")
        self.employees = employees


# ---------------------------------------------------------------- reading
def _read_rows(filename, content):
    name = (filename or "").lower()
    if name.endswith(".xls") and not name.endswith(".xlsx"):
        raise ReportError("Старый формат .xls не поддерживается. Откройте файл в Excel и "
                          "сохраните как .xlsx (Файл → Сохранить как → Книга Excel).")
    if name.endswith((".xlsx", ".xlsm")) or content[:2] == b"PK":
        try:
            import openpyxl
        except ImportError:
            raise ReportError("На сервере не установлен openpyxl (добавьте его в requirements.txt).")
        try:
            wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        except Exception as e:
            raise ReportError(f"Не удалось открыть Excel-файл: {e}")
        rows = []
        for ws in wb.worksheets:
            for row in ws.iter_rows(values_only=True):
                rows.append(list(row))
        wb.close()
        return rows
    if name.endswith((".csv", ".txt")) or not name:
        text = None
        for enc in ("utf-8-sig", "cp1251"):
            try:
                text = content.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise ReportError("Не удалось прочитать CSV-файл (неизвестная кодировка).")
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=";,\t")
        except csv.Error:
            dialect = csv.excel
            dialect.delimiter = ";" if text.count(";") > text.count(",") else ","
        return [list(r) for r in csv.reader(io.StringIO(text), dialect)]
    raise ReportError("Поддерживаются файлы .xlsx и .csv")


# ---------------------------------------------------------------- values
def _to_date(v):
    if isinstance(v, datetime.datetime):
        return v.date()
    if isinstance(v, datetime.date):
        return v
    if isinstance(v, str):
        m = DATE_RE.search(v)
        if not m:
            return None
        a, b, c = m.groups()
        try:
            if len(a) == 4:                      # 2025-12-01
                return datetime.date(int(a), int(b), int(c))
            year = int(c) if len(c) == 4 else 2000 + int(c)
            return datetime.date(year, int(b), int(a))  # 01.12.2025 (day first)
        except ValueError:
            return None
    return None


def _to_time(v):
    if isinstance(v, datetime.datetime):
        if v.hour == 0 and v.minute == 0 and v.second == 0:
            return None  # pure date
        return f"{v.hour:02d}:{v.minute:02d}"
    if isinstance(v, datetime.time):
        return f"{v.hour:02d}:{v.minute:02d}"
    if isinstance(v, float) and 0 < v < 1:      # Excel time as fraction of day
        minutes = int(round(v * 24 * 60))
        return f"{minutes // 60:02d}:{minutes % 60:02d}"
    if isinstance(v, str):
        m = TIME_RE.search(v)
        if m:
            return f"{int(m.group(1)):02d}:{m.group(2)}"
    return None


def _norm(v):
    return str(v).strip().lower() if v is not None else ""


def _matches(text, words):
    return any(w in text for w in words) and not any(x in text for x in EXCLUDE_HEADERS)


# ---------------------------------------------------------------- layout
def _find_header(rows):
    for i, row in enumerate(rows[:40]):
        cells = [_norm(c) for c in row]
        date_col = next((j for j, c in enumerate(cells) if any(w in c for w in DATE_HEADERS)), None)
        in_col = next((j for j, c in enumerate(cells) if _matches(c, IN_HEADERS)), None)
        out_col = next((j for j, c in enumerate(cells) if j != in_col and _matches(c, OUT_HEADERS)), None)
        if in_col is not None and out_col is not None:
            name_col = next((j for j, c in enumerate(cells)
                             if j not in (in_col, out_col, date_col)
                             and any(w in c for w in NAME_HEADERS)), None)
            return i, date_col, in_col, out_col, name_col
    return None


def _pick_employee(names, employee, name_hints):
    """Return the employee name to keep, or None if the report has one person."""
    distinct = sorted({n for n in names if n})
    if len(distinct) <= 1:
        return None
    if employee:
        e = employee.strip().lower()
        for n in distinct:
            if n.lower() == e:
                return n
    for hint in name_hints:
        parts = [p for p in re.split(r"[^0-9a-zа-яё]+", (hint or "").lower()) if len(p) > 2]
        if not parts:
            continue
        hits = [n for n in distinct if all(p in n.lower() for p in parts)]
        if len(hits) == 1:
            return hits[0]
    raise NeedEmployee(distinct)


def parse_report(filename, content, employee=None, name_hints=()):
    rows = [r for r in _read_rows(filename, content) if any(c not in (None, "") for c in r)]
    if not rows:
        raise ReportError("Файл пустой.")

    records = []  # (date, name, [times]) or (date, name, in, out)
    header = _find_header(rows)
    if header:
        h, date_col, in_col, out_col, name_col = header
        last_date = None
        for row in rows[h + 1:]:
            get = lambda j: row[j] if j is not None and j < len(row) else None
            d = _to_date(get(date_col)) if date_col is not None else None
            if d is None:
                d = _to_date(get(in_col)) or next((_to_date(c) for c in row if _to_date(c)), None)
            if d is None:
                d = last_date  # merged date cells
            if d is None:
                continue
            last_date = d
            name = str(get(name_col)).strip() if name_col is not None and get(name_col) else ""
            records.append((d, name, _to_time(get(in_col)), _to_time(get(out_col))))
        mode = "columns"
    else:
        # Generic: any row with a date and time(s); one punch or several per row
        for row in rows:
            d = next((dd for dd in (_to_date(c) for c in row) if dd), None)
            if not d:
                continue
            times = [t for t in (_to_time(c) for c in row) if t]
            if not times:
                continue
            name = next((str(c).strip() for c in row
                         if isinstance(c, str) and not _to_date(c) and not _to_time(c)
                         and re.search(r"[A-Za-zА-Яа-яЁё]{3,}", c)), "")
            records.append((d, name, min(times), max(times) if len(times) > 1 else None))
        mode = "punches"

    if not records:
        raise ReportError("В файле не найдено дат и времени прихода/ухода. "
                          "Пришлите пример отчёта, чтобы настроить импорт под его формат.")

    keep = _pick_employee([r[1] for r in records], employee, name_hints)
    if keep is not None:
        records = [r for r in records if r[1] == keep]

    per_day = {}  # date -> (arrivals, departures)
    for d, _name, t_in, t_out in records:
        ins, outs = per_day.setdefault(d, ([], []))
        if mode == "columns":
            if t_in:
                ins.append(t_in)
            if t_out:
                outs.append(t_out)
        else:
            # raw punches: every time is just a punch, earliest = in, latest = out
            for t in (t_in, t_out):
                if t:
                    ins.append(t)
                    outs.append(t)

    result = {}
    for d, (ins, outs) in per_day.items():
        keldi = min(ins) if ins else ""
        ketdi = max(outs) if outs else ""
        if mode != "columns" and ketdi == keldi:
            ketdi = ""  # only one punch that day
        if not keldi and not ketdi:
            continue
        result.setdefault(f"{d.year}-{d.month:02d}", {})[str(d.day)] = {"keldi": keldi, "ketdi": ketdi}

    if not result:
        raise ReportError("В файле нет отметок прихода/ухода.")
    return result, {"mode": mode, "employee": keep}
