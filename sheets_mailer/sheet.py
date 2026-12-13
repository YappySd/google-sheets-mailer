"""Работа с таблицей получателей: Google Таблица через gspread или локальный Excel.

Оба варианта дают один интерфейс, поэтому рассылка не знает, откуда пришли строки.
Первая строка листа считается шапкой.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from .config import Config


class SheetError(Exception):
    pass


@dataclass
class Row:
    number: int  # номер строки в таблице (шапка = 1)
    values: dict[str, str]

    def get(self, column: str) -> str:
        return (self.values.get(column) or "").strip()


class SheetBackend(Protocol):
    def read_rows(self) -> list[Row]: ...

    def ensure_columns(self, names: list[str]) -> None: ...

    def update_row(self, number: int, values: dict[str, str]) -> None: ...

    def read_blacklist(self) -> list[str]: ...

    def add_to_blacklist(self, email: str, reason: str, when: datetime) -> None: ...


BLACKLIST_HEADER = ["Email", "Добавлен", "Причина"]


def _rows_from_values(values: list[list[str]]) -> tuple[list[str], list[Row]]:
    if not values:
        return [], []
    header = [str(h).strip() for h in values[0]]
    rows: list[Row] = []
    for i, raw in enumerate(values[1:], start=2):
        cells = [("" if c is None else str(c)) for c in raw]
        if not any(c.strip() for c in cells):
            continue
        cells += [""] * (len(header) - len(cells))
        rows.append(Row(i, {h: cells[j] for j, h in enumerate(header) if h}))
    return header, rows


def _col_letter(index: int) -> str:
    """1 -> A, 27 -> AA."""
    letters = ""
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


class GoogleSheet:
    """Google Таблица через сервисный аккаунт.

    Шапку держим в памяти, а запись делаем одним batch_update на строку,
    чтобы не упираться в квоту Sheets API (60 запросов записи в минуту).
    """

    def __init__(self, worksheet, blacklist_ws=None, retries: int = 4, sleep=time.sleep):
        self.ws = worksheet
        self.blacklist_ws = blacklist_ws
        self.header: list[str] = []
        self.retries = retries
        self.sleep = sleep

    @classmethod
    def open(cls, cfg: Config) -> GoogleSheet:
        import gspread

        creds = cfg.path(cfg.sheet.credentials_file)
        if not creds.exists():
            raise SheetError(f"Нет файла сервисного аккаунта {creds}. Как его получить, написано в README.")
        client = gspread.service_account(filename=str(creds))
        try:
            book = client.open_by_key(cfg.sheet.spreadsheet_id)
        except gspread.SpreadsheetNotFound as exc:
            raise SheetError(
                "Таблица не найдена. Проверьте ID и откройте доступ к ней для "
                "e-mail сервисного аккаунта (кнопка «Настройки доступа»)."
            ) from exc
        try:
            ws = book.worksheet(cfg.sheet.worksheet)
        except gspread.WorksheetNotFound as exc:
            raise SheetError(f"В таблице нет листа «{cfg.sheet.worksheet}»") from exc
        try:
            bl = book.worksheet(cfg.sheet.blacklist_worksheet)
        except gspread.WorksheetNotFound:
            bl = book.add_worksheet(cfg.sheet.blacklist_worksheet, rows=1000, cols=3)
            bl.append_row(BLACKLIST_HEADER)
        return cls(ws, bl)

    def _call(self, fn, *args, **kwargs):
        """Повтор при 429 и 5xx с растущей паузой."""
        delay = 2.0
        for attempt in range(self.retries + 1):
            try:
                return fn(*args, **kwargs)
            except Exception as exc:  # gspread.exceptions.APIError и сетевые ошибки
                code = getattr(getattr(exc, "response", None), "status_code", None)
                retriable = code in {429, 500, 502, 503, 504} or code is None
                if not retriable or attempt == self.retries:
                    raise
                self.sleep(delay)
                delay *= 2

    def read_rows(self) -> list[Row]:
        values = self._call(self.ws.get_all_values)
        self.header, rows = _rows_from_values(values)
        return rows

    def ensure_columns(self, names: list[str]) -> None:
        if not self.header:
            self.header = [h.strip() for h in self._call(self.ws.row_values, 1)]
        missing = [n for n in names if n not in self.header]
        if not missing:
            return
        start = len(self.header) + 1
        cells = [
            {"range": f"{_col_letter(start + i)}1", "values": [[name]]} for i, name in enumerate(missing)
        ]
        self._call(self.ws.batch_update, cells)
        self.header.extend(missing)

    def update_row(self, number: int, values: dict[str, str]) -> None:
        data = []
        for column, value in values.items():
            if column not in self.header:
                raise SheetError(f"Нет колонки «{column}» в шапке")
            col = self.header.index(column) + 1
            data.append({"range": f"{_col_letter(col)}{number}", "values": [[value]]})
        if data:
            self._call(self.ws.batch_update, data)

    def read_blacklist(self) -> list[str]:
        if self.blacklist_ws is None:
            return []
        values = self._call(self.blacklist_ws.col_values, 1)
        return [v.strip() for v in values[1:] if v and v.strip()]

    def add_to_blacklist(self, email: str, reason: str, when: datetime) -> None:
        if self.blacklist_ws is None:
            return
        row = [email, when.strftime("%Y-%m-%d %H:%M"), reason]
        self._call(self.blacklist_ws.append_row, row)


class XlsxSheet:
    """Тот же интерфейс поверх .xlsx: для демо и для тех, кто держит базу в Excel."""

    def __init__(self, path: Path, worksheet: str, blacklist_worksheet: str):
        self.path = Path(path)
        self.worksheet = worksheet
        self.blacklist_worksheet = blacklist_worksheet
        self.header: list[str] = []
        if not self.path.exists():
            raise SheetError(f"Нет файла {self.path}")

    @classmethod
    def open(cls, cfg: Config) -> XlsxSheet:
        return cls(cfg.path(cfg.sheet.xlsx_path), cfg.sheet.worksheet, cfg.sheet.blacklist_worksheet)

    def _book(self):
        from openpyxl import load_workbook

        return load_workbook(self.path)

    def _sheet(self, book, name: str, create: bool = False):
        if name in book.sheetnames:
            return book[name]
        if not create:
            raise SheetError(f"В файле нет листа «{name}»")
        ws = book.create_sheet(name)
        ws.append(BLACKLIST_HEADER)
        return ws

    def read_rows(self) -> list[Row]:
        book = self._book()
        ws = self._sheet(book, self.worksheet)
        values = [list(r) for r in ws.iter_rows(values_only=True)]
        self.header, rows = _rows_from_values(values)
        return rows

    def ensure_columns(self, names: list[str]) -> None:
        book = self._book()
        ws = self._sheet(book, self.worksheet)
        header = [("" if c.value is None else str(c.value).strip()) for c in ws[1]]
        while header and not header[-1]:
            header.pop()
        changed = False
        for name in names:
            if name not in header:
                header.append(name)
                ws.cell(row=1, column=len(header), value=name)
                changed = True
        self.header = header
        if changed:
            book.save(self.path)

    def update_row(self, number: int, values: dict[str, str]) -> None:
        book = self._book()
        ws = self._sheet(book, self.worksheet)
        header = [("" if c.value is None else str(c.value).strip()) for c in ws[1]]
        for column, value in values.items():
            if column not in header:
                raise SheetError(f"Нет колонки «{column}» в шапке")
            ws.cell(row=number, column=header.index(column) + 1, value=value)
        book.save(self.path)

    def read_blacklist(self) -> list[str]:
        book = self._book()
        if self.blacklist_worksheet not in book.sheetnames:
            return []
        ws = book[self.blacklist_worksheet]
        out = []
        for i, (value, *_rest) in enumerate(ws.iter_rows(values_only=True)):
            if i == 0 or value is None:
                continue
            if str(value).strip():
                out.append(str(value).strip())
        return out

    def add_to_blacklist(self, email: str, reason: str, when: datetime) -> None:
        book = self._book()
        ws = self._sheet(book, self.blacklist_worksheet, create=True)
        ws.append([email, when.strftime("%Y-%m-%d %H:%M"), reason])
        book.save(self.path)


def open_sheet(cfg: Config) -> SheetBackend:
    if cfg.sheet.backend == "xlsx":
        return XlsxSheet.open(cfg)
    return GoogleSheet.open(cfg)
