"""Демо целиком на заглушках: настоящие письма никуда не уходят.

Таблица — локальный Excel с тем же интерфейсом, что и Google Таблица.
Почтовый сервер — локальный SMTP-перехватчик (aiosmtpd), он принимает письма
по настоящему протоколу SMTP и складывает их в папку outbox как .eml.
Сервер отписки поднимается на localhost, и демо нажимает ссылку из полученного письма.

Сценарий на два «дня» с лимитом 6 писем в день:
  1. предпросмотр трёх писем без отправки;
  2. день 1: 6 писем, неверный адрес, дубль, стоп-лист, адрес, который сервер отклонил;
  3. получатель нажимает «Отписаться» в письме;
  4. повторный запуск в тот же день: лимит исчерпан, ничего не уходит;
  5. день 2: рассылка продолжается с места остановки.
"""

from __future__ import annotations

import csv
import re
import shutil
import threading
import time
import urllib.request
from datetime import datetime, timedelta
from email import message_from_bytes, policy
from pathlib import Path
from zoneinfo import ZoneInfo

from .campaign import Campaign, mark_unsubscribed
from .config import config_from_dict
from .journal import Journal
from .sheet import XlsxSheet
from .transport import PreviewTransport, SmtpTransport
from .unsubscribe import make_app, serve

ROOT = Path(__file__).resolve().parent.parent
TZ = ZoneInfo("Europe/Kyiv")
SMTP_PORT = 2525
WEB_PORT = 8765

HEADER = ["Email", "Имя", "Компания", "Город", "Менеджер", "Вложение"]
RECIPIENTS = [
    ["oksana@textil-dim.example", "Оксана", "Текстиль-Дім", "Харків", "Ірина Бондар", "kp-textil-dim.pdf"],
    ["sales@kvitka-shop.example", "Андрій", "Квітка", "Полтава", "Ірина Бондар", ""],
    ["maria.lysenko@domivka.example", "Марія", "Домівка", "Київ", "Сергій Ткач", "kp-domivka.pdf"],
    ["olena@teplo.example", "Олена", "Тепло", "Суми", "Сергій Ткач", ""],
    ["info@dim-i-sad", "Віктор", "Дім і сад", "Дніпро", "Ірина Бондар", ""],
    ["petro@lyon-tekstyl.example", "Петро", "Льон-Текстиль", "Житомир", "Сергій Ткач", ""],
    ["sales@kvitka-shop.example", "Андрій", "Квітка (дубль)", "Полтава", "Ірина Бондар", ""],
    ["buy@spamlist.example", "Ігор", "Розпродаж-24", "Одеса", "Ірина Бондар", ""],
    ["natalia@zatyshna-hata.example", "Наталія", "Затишна хата", "Вінниця", "Сергій Ткач", ""],
    ["closed@bounce.example", "Тарас", "Закритий магазин", "Чернігів", "Ірина Бондар", ""],
    ["yulia@podushka.example", "Юлія", "Подушка", "Львів", "Сергій Ткач", ""],
    ["roman@komfort-plus.example", "Роман", "Комфорт+", "Херсон", "Ірина Бондар", "kp-komfort.pdf"],
    ["svitlana@lavanda.example", "Світлана", "Лаванда", "Ужгород", "Сергій Ткач", ""],
    ["denys@nichka.example", "Денис", "Нічка", "Рівне", "Ірина Бондар", ""],
    ["halyna@vovna.example", "Галина", "Вовна", "Луцьк", "Сергій Ткач", ""],
]
BLACKLIST = [["@spamlist.example", "2026-11-02 12:10", "скарга на спам"]]


class CatcherHandler:
    """SMTP-перехватчик: принимает письма и кладёт в папку. Адреса @bounce.example
    отклоняет кодом 550, как настоящий сервер для несуществующего ящика."""

    def __init__(self, outbox: Path):
        self.outbox = outbox
        self.count = 0
        self.lock = threading.Lock()

    async def handle_RCPT(self, server, session, envelope, address, rcpt_options):
        if address.lower().endswith("@bounce.example"):
            return "550 5.1.1 The email account that you tried to reach does not exist"
        envelope.rcpt_tos.append(address)
        return "250 OK"

    async def handle_DATA(self, server, session, envelope):
        with self.lock:
            self.count += 1
            name = f"{self.count:03d}_{envelope.rcpt_tos[0]}.eml"
        (self.outbox / name).write_bytes(envelope.original_content or envelope.content)
        return "250 Message accepted for delivery"


def make_pdf(path: Path, title: str, lines: list[str]) -> None:
    """Небольшой PDF для вложения (прайс или КП), рисуется Pillow."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (1240, 1754), "white")
    d = ImageDraw.Draw(img)
    try:
        big = ImageFont.truetype("DejaVuSans-Bold.ttf", 54)
        small = ImageFont.truetype("DejaVuSans.ttf", 34)
    except OSError:
        big = small = ImageFont.load_default()
    d.rectangle([0, 0, 1240, 24], fill="#1f6f4a")
    d.text((90, 120), title, font=big, fill="#1d2a24")
    for i, line in enumerate(lines):
        d.text((90, 240 + i * 60), line, font=small, fill="#333333")
    img.save(path, "PDF", resolution=150)


def build_demo_files(out: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    out.mkdir(parents=True, exist_ok=True)
    files = out / "files"
    files.mkdir(exist_ok=True)
    make_pdf(
        files / "price-winter-2026.pdf",
        "Прайс «Затишок», зима 2026",
        [
            "Плед флісовий 150x200 ........ 289 грн",
            "Плед вовняний 140x200 ........ 940 грн",
            "Ковдра зимова 172x205 ........ 1 150 грн",
            "Подушка 50x70 ................ 310 грн",
        ],
    )
    for name, company in [("kp-textil-dim.pdf", "Текстиль-Дім"), ("kp-domivka.pdf", "Домівка")]:
        make_pdf(
            files / name,
            f"Пропозиція для «{company}»",
            [
                "Знижка 7% на перше замовлення",
                "Відстрочка оплати 14 днів",
                "Доставка Новою поштою за наш рахунок",
            ],
        )
    # kp-komfort.pdf нарочно нет: в демо это ошибка «нет файла вложения».

    book = Workbook()
    ws = book.active
    ws.title = "Получатели"
    ws.append(HEADER)
    for row in RECIPIENTS:
        ws.append(row)
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="D9EAD3")
    bl = book.create_sheet("Стоп-лист")
    bl.append(["Email", "Добавлен", "Причина"])
    for row in BLACKLIST:
        bl.append(row)
    book.save(out / "recipients.xlsx")


def demo_config(out: Path, smtp_port: int, web_port: int):
    data = {
        "campaign": "zima-2026",
        "journal_path": "data/journal.sqlite3",
        "sheet": {"backend": "xlsx", "xlsx_path": "recipients.xlsx"},
        "fields": {"name": "Имя", "company": "Компания", "city": "Город", "manager": "Менеджер"},
        "message": {
            "from_email": "opt@zatyshok.example",
            "from_name": "ТД «Затишок»",
            "reply_to": "sales@zatyshok.example",
            "subject": "{{ name }}, зимовий прайс для «{{ company }}»",
            "template_dir": str(ROOT / "templates"),
            "attachments": ["files/price-winter-2026.pdf"],
            "attachments_dir": "files",
        },
        "transport": {"kind": "smtp", "host": "127.0.0.1", "port": smtp_port, "security": "none"},
        "limits": {
            "daily_limit": 6,
            "delay_min": 0.3,
            "delay_max": 0.8,
            "batch_size": 4,
            "batch_pause": 1.0,
            "max_attempts": 3,
            "timezone": "Europe/Kyiv",
        },
        "unsubscribe": {
            "base_url": f"http://127.0.0.1:{web_port}",
            "mailto": "unsubscribe@zatyshok.example",
            "secret": "demo-secret-not-for-production",
        },
    }
    return config_from_dict(data, base_dir=out)


def export_csv(sheet: XlsxSheet, path: Path) -> None:
    rows = sheet.read_rows()
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["Строка", *sheet.header])
        for r in rows:
            w.writerow([r.number, *(r.values.get(h, "") for h in sheet.header)])


def run_demo(out: Path, smtp_port: int = SMTP_PORT, web_port: int = WEB_PORT) -> int:
    from aiosmtpd.controller import Controller

    out = out.resolve()
    if out.exists():
        shutil.rmtree(out)
    build_demo_files(out)
    outbox = out / "outbox"
    outbox.mkdir()
    transcript = (out / "demo.log").open("w", encoding="utf-8")
    t0 = time.monotonic()
    day = [datetime(2026, 12, 14, 10, 0, tzinfo=TZ)]

    def clock():
        return day[0] + timedelta(seconds=time.monotonic() - t0)

    def log(line: str):
        stamp = clock().strftime("%d.%m %H:%M:%S")
        text = f"{stamp}  {line}"
        print(text, flush=True)
        transcript.write(text + "\n")

    def step(title: str):
        print()
        transcript.write("\n")
        log(f"== {title}")

    cfg = demo_config(out, smtp_port, web_port)
    sheet = XlsxSheet.open(cfg)
    journal = Journal(cfg.path(cfg.journal_path))

    handler = CatcherHandler(outbox)
    smtp = Controller(handler, hostname="127.0.0.1", port=smtp_port)
    smtp.start()

    def on_unsubscribe(email: str):
        n = mark_unsubscribed(cfg, XlsxSheet.open(cfg), email, clock())
        log(f"   сервер отписки: {email} в стоп-листе, строк помечено: {n}")

    web = serve(
        make_app(cfg.unsubscribe.secret, on_unsubscribe, cfg.message.from_name), "127.0.0.1", web_port
    )
    threading.Thread(target=web.serve_forever, daemon=True).start()

    def campaign(transport):
        return Campaign(cfg, sheet, transport, journal, clock=clock, log=log)

    def smtp_transport():
        return SmtpTransport("127.0.0.1", smtp_port, security="none")

    def summary(report):
        log(
            f"Итог: отправлено {report.sent}, ошибок {report.errors}, осталось {report.remaining}, "
            f"за день {report.daily_used} из {report.daily_limit}"
            + (f" ({report.stopped})" if report.stopped else "")
        )
        for reason, n in report.skipped.items():
            log(f"   пропущено ({reason}): {n}")

    try:
        step("Предпросмотр: 3 письма в папку, без отправки и без записи в таблицу")
        preview = PreviewTransport(out / "preview")
        r = campaign(preview).run(preview=True, limit=3)
        log(f"Собрано писем: {r.previewed} -> {preview.folder.relative_to(out)}")

        step("День 1: рассылка, лимит 6 писем в день")
        summary(campaign(smtp_transport()).run())

        step("Получатель нажал «Відписатися» в письме")
        first = sorted(outbox.glob("*.eml"))[0]
        msg = message_from_bytes(first.read_bytes(), policy=policy.default)
        url = re.search(r"<(http[^>]+)>", msg["List-Unsubscribe"]).group(1)
        log(f"   письмо {first.name}, ссылка {url[:60]}...")
        with urllib.request.urlopen(url, timeout=5) as resp:  # страница с кнопкой
            assert resp.status == 200
        req = urllib.request.Request(url, data=b"List-Unsubscribe=One-Click", method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
        (out / "unsubscribe_page.html").write_bytes(urllib.request.urlopen(url, timeout=5).read())

        step("День 1, повторный запуск: лимит уже исчерпан")
        summary(campaign(smtp_transport()).run())

        step("День 2: продолжаем с места остановки")
        day[0] = datetime(2026, 12, 15, 10, 0, tzinfo=TZ)
        summary(campaign(smtp_transport()).run())

        export_csv(sheet, out / "result.csv")
        print()
        log(f"Писем принял перехватчик: {handler.count} -> {outbox.relative_to(out)}")
        log(
            f"Таблица после рассылки: {(out / 'recipients.xlsx').relative_to(out)}, "
            f"{(out / 'result.csv').relative_to(out)}"
        )
    finally:
        web.shutdown()
        smtp.stop()
        journal.close()
        transcript.close()
    return 0
