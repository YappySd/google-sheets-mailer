import pytest

from sheets_mailer.message import AttachmentProblem, Letter, build_message
from sheets_mailer.templates import LetterTemplates, TemplateProblem, html_to_text


def write(tmp_path, html, txt=None):
    (tmp_path / "l.html").write_text(html, encoding="utf-8")
    if txt is not None:
        (tmp_path / "l.txt").write_text(txt, encoding="utf-8")
    return tmp_path


def test_render_escapes_html_but_not_subject(tmp_path):
    t = LetterTemplates(write(tmp_path, "<p>{{ name }}</p>"), "Для {{ name }}", "l.html", "l.txt")
    subject, html, text = t.render({"name": "Tom & <Jerry>"})
    assert subject == "Для Tom & <Jerry>"
    assert "Tom &amp; &lt;Jerry&gt;" in html
    assert text.strip() == "Tom & <Jerry>"


def test_missing_field_is_reported(tmp_path):
    t = LetterTemplates(write(tmp_path, "<p>{{ city }}</p>"), "x", "l.html", "")
    with pytest.raises(TemplateProblem, match="city"):
        t.render({})


def test_missing_template_file(tmp_path):
    with pytest.raises(TemplateProblem, match="Нет файла"):
        LetterTemplates(tmp_path, "x", "nope.html", "")


def test_text_template_used_when_present(tmp_path):
    t = LetterTemplates(write(tmp_path, "<p>html</p>", "Текст {{ n }}"), "x", "l.html", "l.txt")
    assert t.render({"n": 1})[2] == "Текст 1"


def test_html_to_text():
    text = html_to_text(
        "<style>p{}</style><h1>Привіт</h1><p>Ось <a href='https://x.example'>каталог</a></p>"
        "<ul><li>раз</li><li>два</li></ul>"
    )
    assert "Привіт" in text and "каталог (https://x.example)" in text
    assert "- раз" in text and "p{}" not in text


def letter(tmp_path, files=()):
    return Letter("to@x.example", "Тема", "<p>Привіт</p>", "Привіт", list(files), "https://u.example/u/t")


def test_message_headers(tmp_path):
    msg = build_message(
        letter(tmp_path),
        from_email="me@shop.example",
        from_name="Магазин",
        reply_to="sales@shop.example",
        unsubscribe_mailto="unsub@shop.example",
    )
    assert "Магазин" in str(msg["From"]) and "me@shop.example" in str(msg["From"])
    assert msg["Reply-To"] == "sales@shop.example"
    assert msg["List-Unsubscribe"] == (
        "<https://u.example/u/t>, <mailto:unsub@shop.example?subject=unsubscribe>"
    )
    assert msg["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert msg["Message-ID"].endswith("@shop.example>")
    assert msg.get_body(("html",)).get_content().strip() == "<p>Привіт</p>"


def test_attachments_and_limits(tmp_path):
    f = tmp_path / "прайс.xlsx"
    f.write_bytes(b"x" * 2048)
    msg = build_message(letter(tmp_path, [f]), from_email="me@shop.example")
    att = list(msg.iter_attachments())
    assert att[0].get_filename() == "прайс.xlsx"
    assert att[0].get_content_type().endswith("spreadsheetml.sheet")
    with pytest.raises(AttachmentProblem, match="лимит"):
        build_message(letter(tmp_path, [f]), from_email="me@shop.example", max_attachments_mb=0.001)
    with pytest.raises(AttachmentProblem, match="нет файла"):
        build_message(letter(tmp_path, [tmp_path / "nope.pdf"]), from_email="me@shop.example")


def test_unsubscribe_header_is_not_encoded(tmp_path):
    long = Letter(
        "to@x.example",
        "Тема",
        "<p>x</p>",
        "x",
        [],
        "https://unsub.shop.example/u/" + "A" * 60 + ".signature123",
    )
    msg = build_message(long, from_email="me@shop.example", unsubscribe_mailto="u@shop.example")
    raw = bytes(msg).decode()
    assert "List-Unsubscribe: <https://unsub.shop.example/u/" + "A" * 60 in raw
    assert "=?utf-8?q?" not in raw.split("List-Unsubscribe:")[1].split("List-Unsubscribe-Post")[0]
    assert "List-Unsubscribe-Post: List-Unsubscribe=One-Click\n" in raw
    smtp_raw = msg.as_bytes(policy=msg.policy.clone(linesep="\r\n"))
    assert b"List-Unsubscribe: <https://unsub" in smtp_raw
