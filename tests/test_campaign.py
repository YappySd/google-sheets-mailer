from openpyxl import load_workbook

from sheets_mailer.campaign import Campaign, is_valid_email, mark_unsubscribed
from sheets_mailer.journal import Journal
from sheets_mailer.sheet import XlsxSheet
from sheets_mailer.transport import PreviewTransport, SendError

from .conftest import Clock, FakeTransport, make_book

ROWS = [
    ("a@x.example", "Анна", "Альфа", ""),
    ("b@x.example", "Борис", "Бета", ""),
    ("bad-address", "Вера", "Гамма", ""),
    ("A@x.example", "Анна", "Альфа дубль", ""),
    ("c@blocked.example", "Глеб", "Дельта", ""),
    ("d@x.example", "Дина", "Эпсилон", ""),
]


def statuses(path):
    ws = load_workbook(path)["Получатели"]
    header = [c.value for c in ws[1]]
    col = header.index("Статус")
    return {r[0]: r[col] for r in ws.iter_rows(min_row=2, values_only=True)} | {
        f"row{i}": r[col] for i, r in enumerate(ws.iter_rows(min_row=2, values_only=True), 2)
    }


def run(cfg, transport, journal, clock=None, **kw):
    sleeps = kw.pop("sleeps", [])
    camp = Campaign(
        cfg,
        XlsxSheet.open(cfg),
        transport,
        journal,
        clock=clock or Clock(),
        sleep=sleeps.append,
        uniform=lambda a, b: a,
        log=lambda s: None,
    )
    return camp.run(**kw)


def test_email_validation():
    assert is_valid_email("ivan.petrenko@shop.com.ua")
    for bad in ["no-at", "a@b", "a..b@x.com", ".a@x.com", "a@-x.com", "a b@x.com"]:
        assert not is_valid_email(bad), bad


def test_marks_bad_rows_and_sends_rest(workdir, make_cfg):
    make_book(workdir / "book.xlsx", ROWS, blacklist=["@blocked.example"])
    cfg = make_cfg()
    t = FakeTransport()
    report = run(cfg, t, Journal(":memory:"))
    assert [m["To"] for m in t.sent] == ["a@x.example", "b@x.example", "d@x.example"]
    st = statuses(workdir / "book.xlsx")
    assert st["row2"] == "отправлено"
    assert st["row4"] == "неверный адрес"
    assert st["row5"] == "дубль"
    assert st["row6"] == "стоп-лист"
    assert report.sent == 3 and report.remaining == 0
    assert t.closed == 1


def test_letter_is_personalised_with_attachment_and_unsubscribe(workdir, make_cfg):
    make_book(workdir / "book.xlsx", [ROWS[0]])
    t = FakeTransport()
    run(make_cfg(), t, Journal(":memory:"))
    msg = t.sent[0]
    assert msg["Subject"] == "Анна, прайс для Альфа"
    assert "https://u.example/u/" in msg["List-Unsubscribe"]
    assert [p.get_filename() for p in msg.iter_attachments()] == ["price.pdf"]
    assert "Добрий день, Анна!" in msg.get_body(("plain",)).get_content()


def test_daily_limit_and_resume_next_day(workdir, make_cfg):
    rows = [(f"u{i}@x.example", f"Имя{i}", f"К{i}", "") for i in range(5)]
    make_book(workdir / "book.xlsx", rows)
    cfg = make_cfg(daily_limit=2)
    journal = Journal(":memory:")
    clock = Clock()
    t = FakeTransport()

    r1 = run(cfg, t, journal, clock)
    assert r1.sent == 2 and r1.remaining == 3 and r1.stopped == "достигнут лимит"
    r2 = run(cfg, t, journal, clock)
    assert r2.sent == 0 and r2.stopped == "дневной лимит исчерпан"

    clock.now = clock.now.replace(day=15)
    r3 = run(cfg, t, journal, clock)
    assert r3.sent == 2
    clock.now = clock.now.replace(day=16)
    r4 = run(cfg, t, journal, clock)
    assert r4.sent == 1 and r4.remaining == 0
    assert len({m["To"] for m in t.sent}) == 5  # без повторов


def test_run_limit_argument(workdir, make_cfg):
    make_book(workdir / "book.xlsx", [(f"u{i}@x.example", "И", "К", "") for i in range(4)])
    t = FakeTransport()
    assert run(make_cfg(), t, Journal(":memory:"), limit=1).sent == 1


def test_pauses_between_letters_and_batches(workdir, make_cfg):
    make_book(workdir / "book.xlsx", [(f"u{i}@x.example", "И", "К", "") for i in range(5)])
    sleeps = []
    run(
        make_cfg(delay_min=3, delay_max=9, batch_size=2, batch_pause=60),
        FakeTransport(),
        Journal(":memory:"),
        sleeps=sleeps,
    )
    # пауз на одну меньше, чем писем; после каждых двух писем добавляется длинная
    assert sleeps == [3, 63, 3, 63]


def test_journal_prevents_double_send_when_sheet_write_failed(workdir, make_cfg):
    make_book(workdir / "book.xlsx", [ROWS[0]])
    cfg = make_cfg()
    journal = Journal(":memory:")
    sheet = XlsxSheet.open(cfg)
    real_update = sheet.update_row
    sheet.update_row = lambda *a, **k: (_ for _ in ()).throw(OSError("нет сети"))
    t = FakeTransport()
    Campaign(cfg, sheet, t, journal, clock=Clock(), sleep=lambda s: None, log=lambda s: None).run()
    assert len(t.sent) == 1
    assert statuses(workdir / "book.xlsx")["row2"] is None

    sheet.update_row = real_update
    report = Campaign(cfg, sheet, t, journal, clock=Clock(), sleep=lambda s: None, log=lambda s: None).run()
    assert len(t.sent) == 1  # второй раз не ушло
    assert report.skipped["уже отправлены (по журналу)"] == 1
    assert statuses(workdir / "book.xlsx")["row2"] == "отправлено"


def test_temporary_error_is_retried_until_max_attempts(workdir, make_cfg):
    make_book(workdir / "book.xlsx", [ROWS[0]])
    cfg = make_cfg(max_attempts=2)
    journal = Journal(":memory:")
    t = FakeTransport({"a@x.example": SendError("temporary", "421 попробуйте позже")})
    assert run(cfg, t, journal).errors == 1
    assert run(cfg, t, journal).errors == 1
    third = run(cfg, t, journal)
    assert third.errors == 0 and third.skipped["исчерпаны попытки"] == 1
    t.errors.clear()
    assert run(cfg, t, journal).sent == 0  # строку не трогаем, пока человек не сбросит статус


def test_rejected_address_is_not_retried(workdir, make_cfg):
    make_book(workdir / "book.xlsx", [ROWS[0], ROWS[1]])
    cfg = make_cfg()
    journal = Journal(":memory:")
    t = FakeTransport({"a@x.example": SendError("recipient", "550 нет ящика")})
    r = run(cfg, t, journal)
    assert r.errors == 1 and r.sent == 1
    assert run(cfg, t, journal).skipped["исчерпаны попытки"] == 1


def test_fatal_error_stops_run(workdir, make_cfg):
    make_book(workdir / "book.xlsx", [ROWS[0], ROWS[1]])
    t = FakeTransport({"a@x.example": SendError("fatal", "550 5.4.5 Daily sending quota exceeded")})
    r = run(make_cfg(), t, Journal(":memory:"))
    assert r.sent == 0 and "quota" in r.stopped
    assert statuses(workdir / "book.xlsx")["row2"] is None  # строка не виновата


def test_missing_attachment_marks_row(workdir, make_cfg):
    make_book(workdir / "book.xlsx", [("a@x.example", "Анна", "Альфа", "kp-none.pdf")])
    r = run(make_cfg(), FakeTransport(), Journal(":memory:"))
    assert r.errors == 1
    assert "kp-none.pdf" in r.outcomes[0].detail


def test_preview_writes_nothing(workdir, make_cfg):
    make_book(workdir / "book.xlsx", ROWS, blacklist=["@blocked.example"])
    before = (workdir / "book.xlsx").read_bytes()
    t = PreviewTransport(workdir / "preview")
    r = run(make_cfg(), t, Journal(":memory:"), preview=True)
    assert r.previewed == 3
    assert len(list((workdir / "preview").glob("*.eml"))) == 3
    assert len(list((workdir / "preview").glob("*.html"))) == 3
    assert (workdir / "book.xlsx").read_bytes() == before


def test_mark_unsubscribed(workdir, make_cfg):
    make_book(workdir / "book.xlsx", ROWS)
    cfg = make_cfg()
    sheet = XlsxSheet.open(cfg)
    assert mark_unsubscribed(cfg, sheet, "A@x.example", Clock()()) == 2
    assert "a@x.example" in sheet.read_blacklist()
    t = FakeTransport()
    run(cfg, t, Journal(":memory:"))
    assert "a@x.example" not in [m["To"] for m in t.sent]
