import csv

from sheets_mailer.demo import run_demo

from .conftest import free_port


def test_demo_end_to_end(tmp_path, capsys):
    out = tmp_path / "demo"
    assert run_demo(out, smtp_port=free_port(), web_port=free_port()) == 0
    assert len(list((out / "outbox").glob("*.eml"))) == 10
    assert len(list((out / "preview").glob("*.eml"))) == 3
    with (out / "result.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f, delimiter=";"))
    by_email = {}
    for r in rows:
        by_email.setdefault(r["Email"], r["Статус"])
    assert by_email["oksana@textil-dim.example"] == "отписался"
    assert by_email["info@dim-i-sad"] == "неверный адрес"
    assert by_email["buy@spamlist.example"] == "стоп-лист"
    assert by_email["closed@bounce.example"] == "ошибка"
    assert by_email["roman@komfort-plus.example"] == "ошибка"
    assert sum(r["Статус"] == "отправлено" for r in rows) == 9
    assert [r["Статус"] for r in rows].count("дубль") == 1
