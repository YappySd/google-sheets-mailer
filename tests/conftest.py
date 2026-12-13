import socket
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from openpyxl import Workbook

from sheets_mailer.config import config_from_dict

ROOT = Path(__file__).resolve().parent.parent
TZ = ZoneInfo("Europe/Kyiv")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeTransport:
    """Записывает письма вместо отправки. errors: email -> SendError."""

    def __init__(self, errors=None):
        self.sent = []
        self.errors = errors or {}
        self.closed = 0

    def send(self, msg):
        exc = self.errors.get(msg["To"])
        if exc:
            raise exc
        self.sent.append(msg)
        return msg["Message-ID"]

    def close(self):
        self.closed += 1


class Clock:
    def __init__(self, start=datetime(2026, 12, 14, 10, 0, tzinfo=TZ)):
        self.now = start

    def __call__(self):
        self.now += timedelta(seconds=10)
        return self.now


def make_book(path: Path, rows, blacklist=()):
    book = Workbook()
    ws = book.active
    ws.title = "Получатели"
    ws.append(["Email", "Имя", "Компания", "Вложение"])
    for r in rows:
        ws.append(list(r))
    bl = book.create_sheet("Стоп-лист")
    bl.append(["Email", "Добавлен", "Причина"])
    for e in blacklist:
        bl.append([e, "2026-12-01 10:00", "тест"])
    book.save(path)


@pytest.fixture
def workdir(tmp_path):
    (tmp_path / "files").mkdir()
    (tmp_path / "files" / "price.pdf").write_bytes(b"%PDF-1.4 test")
    return tmp_path


@pytest.fixture
def make_cfg(workdir):
    def factory(**limits):
        data = {
            "campaign": "test",
            "sheet": {"backend": "xlsx", "xlsx_path": "book.xlsx"},
            "fields": {"name": "Имя", "company": "Компания"},
            "message": {
                "from_email": "opt@shop.example",
                "from_name": "Магазин",
                "subject": "{{ name }}, прайс для {{ company }}",
                "template_dir": str(ROOT / "templates"),
                "attachments": ["files/price.pdf"],
                "attachments_dir": "files",
            },
            "transport": {"host": "127.0.0.1", "port": 25, "security": "none"},
            "limits": {"daily_limit": 100, "delay_min": 1, "delay_max": 2, "batch_size": 0, **limits},
            "unsubscribe": {"base_url": "https://u.example", "secret": "s3cret"},
        }
        # шаблону нужны city и manager
        data["fields"].update({"city": "Компания", "manager": "Имя"})
        return config_from_dict(data, base_dir=workdir)

    return factory
