"""Картинки для README из настоящего демо-прогона.

    python -m sheets_mailer demo --out out/demo
    python tools/render_docs.py out/demo docs

Ничего не выдумывает: лог берётся из demo.log, таблица из recipients.xlsx после рассылки,
письмо из .eml, который принял SMTP-перехватчик, страницы отписки из ответов сервера.
"""

from __future__ import annotations

import html
import re
import sys
from email import message_from_bytes, policy
from pathlib import Path

from openpyxl import load_workbook
from PIL import Image, ImageDraw, ImageFont

FONTS = "/usr/share/fonts/truetype"


def font(name: str, size: int):
    paths = {
        "mono": f"{FONTS}/dejavu/DejaVuSansMono.ttf",
        "mono-b": f"{FONTS}/dejavu/DejaVuSansMono-Bold.ttf",
        "sans": f"{FONTS}/liberation/LiberationSans-Regular.ttf",
        "sans-b": f"{FONTS}/liberation/LiberationSans-Bold.ttf",
        "serif": f"{FONTS}/dejavu/DejaVuSerif.ttf",
        "serif-b": f"{FONTS}/dejavu/DejaVuSerif-Bold.ttf",
    }
    return ImageFont.truetype(paths[name], size)


def fit(d: ImageDraw.ImageDraw, text: str, f, width: int) -> str:
    if d.textlength(text, font=f) <= width:
        return text
    while text and d.textlength(text + "…", font=f) > width:
        text = text[:-1]
    return text + "…"


def wrap(d, text: str, f, width: int) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if d.textlength(trial, font=f) <= width:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def save(img: Image.Image, path: Path):
    # Без лишних метаданных: только пиксели.
    clean = Image.new(img.mode, img.size)
    clean.paste(img)
    clean.save(path, optimize=True)


# ---------- лог запуска ----------


def render_run(log_path: Path, out: Path):
    lines = log_path.read_text(encoding="utf-8").splitlines()
    f, fb = font("mono", 19), font("mono-b", 19)
    lh, pad, top = 29, 34, 64
    width = 1600
    height = top + pad + lh * len(lines) + pad
    img = Image.new("RGB", (width, height), "#14201b")
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, width, 44], fill="#0d1612")
    for i, c in enumerate(["#e0625a", "#e3b341", "#5bb974"]):
        d.ellipse([20 + i * 26, 15, 34 + i * 26, 29], fill=c)
    d.text(
        (width // 2, 22), "python -m sheets_mailer demo", font=font("mono", 16), fill="#7d958a", anchor="mm"
    )
    y = top
    for line in lines:
        color, fnt = "#c9d6cf", f
        body = line[15:] if len(line) > 15 else line
        if body.startswith("=="):
            color, fnt = "#f2c94c", fb
        elif body.lstrip().startswith(">"):
            color = "#7fd69a"
        elif body.lstrip().startswith("x "):
            color = "#ff8a80"
        elif body.startswith("Итог") or body.startswith("Писем"):
            color, fnt = "#ffffff", fb
        elif "сервер отписки" in body or "Дневной лимит" in body:
            color = "#8ab4f8"
        if line[:14].strip():
            d.text((pad, y), line[:14], font=f, fill="#5f7a6e")
            d.text(
                (pad + d.textlength(line[:15], font=f), y),
                fit(d, body, fnt, width - 2 * pad - 200),
                font=fnt,
                fill=color,
            )
        y += lh
    save(img, out / "run.png")


# ---------- таблица ----------

STATUS_COLORS = {
    "отправлено": ("#ceead6", "#0d652d"),
    "отписался": ("#e8eaed", "#3c4043"),
    "ошибка": ("#fad2cf", "#a50e0e"),
    "неверный адрес": ("#feefc3", "#7a4a00"),
    "дубль": ("#feefc3", "#7a4a00"),
    "стоп-лист": ("#e8eaed", "#3c4043"),
}


def render_table(xlsx: Path, out: Path):
    ws = load_workbook(xlsx)["Получатели"]
    header = [c.value for c in ws[1]]
    rows = [list(r) for r in ws.iter_rows(min_row=2, values_only=True)]
    show = ["Email", "Имя", "Компания", "Вложение", "Статус", "Отправлено", "Ошибка", "Попыток"]
    widths = [300, 90, 170, 150, 150, 190, 380, 90]
    letters = "ABCDEFGHIJKL"
    idx = [header.index(h) for h in show]
    f, fb, fs = font("sans", 17), font("sans-b", 17), font("sans", 14)
    rowh, num_w, top = 34, 46, 110
    width = num_w + sum(widths)
    height = top + rowh * (len(rows) + 2) + 20
    img = Image.new("RGB", (width, height), "white")
    d = ImageDraw.Draw(img)
    # шапка Google Таблиц
    d.rectangle([0, 0, width, 64], fill="#f9fbfd")
    d.rounded_rectangle([18, 16, 50, 48], 4, fill="#188038")
    for k in range(3):
        d.line([24, 25 + k * 8, 44, 25 + k * 8], fill="white", width=2)
    d.text((64, 14), "Рассылка «Затишок», зима 2026", font=font("sans", 20), fill="#202124")
    d.text((64, 40), "Файл   Правка   Вид   Вставка   Формат   Данные", font=fs, fill="#5f6368")
    d.rectangle([0, 64, width, 76], fill="#eef2f6")
    tab_y = height - 30
    # заголовки колонок A, B, C
    y = top - rowh
    d.rectangle([0, y, width, y + rowh], fill="#f8f9fa")
    x = num_w
    for i, w in enumerate(widths):
        d.text((x + w // 2, y + rowh // 2), letters[idx[i]], font=fs, fill="#5f6368", anchor="mm")
        x += w
    # строки
    all_rows = [header] + rows
    for r_i, row in enumerate(all_rows):
        y = top + r_i * rowh
        d.rectangle([0, y, num_w, y + rowh], fill="#f8f9fa")
        d.text((num_w // 2, y + rowh // 2), str(r_i + 1), font=fs, fill="#5f6368", anchor="mm")
        if r_i == 0:
            d.rectangle([num_w, y, width, y + rowh], fill="#d9ead3")
        x = num_w
        for c_i, (col, w) in enumerate(zip(idx, widths, strict=True)):
            value = "" if row[col] is None else str(row[col])
            if r_i == 0:
                d.text((x + 8, y + 8), fit(d, value, fb, w - 14), font=fb, fill="#202124")
            elif show[c_i] == "Статус" and value:
                bg, fg = STATUS_COLORS.get(value, ("#e8eaed", "#3c4043"))
                tw = d.textlength(value, font=fs)
                d.rounded_rectangle([x + 8, y + 7, x + 22 + tw, y + rowh - 7], 10, fill=bg)
                d.text((x + 15, y + rowh // 2), value, font=fs, fill=fg, anchor="lm")
            else:
                color = "#a50e0e" if show[c_i] == "Ошибка" else "#202124"
                d.text((x + 8, y + 8), fit(d, value, f, w - 14), font=f, fill=color)
            x += w
    # сетка
    for r_i in range(len(all_rows) + 2):
        yy = top - rowh + r_i * rowh
        d.line([0, yy, width, yy], fill="#e2e3e3")
    x = num_w
    d.line([num_w, top - rowh, num_w, top + rowh * len(all_rows)], fill="#c0c0c0")
    for w in widths:
        x += w
        d.line([x, top - rowh, x, top + rowh * len(all_rows)], fill="#e2e3e3")
    # вкладки листов
    d.rectangle([0, tab_y - 6, width, height], fill="#f1f3f4")
    d.rectangle([60, tab_y - 6, 210, height], fill="white")
    d.text((80, tab_y + 2), "Получатели", font=fb, fill="#188038")
    d.text((240, tab_y + 2), "Стоп-лист", font=f, fill="#5f6368")
    save(img, out / "table.png")


# ---------- письмо ----------


def render_letter(eml: Path, out: Path):
    msg = message_from_bytes(eml.read_bytes(), policy=policy.default)
    text = msg.get_body(("plain",)).get_content()
    body_html = msg.get_body(("html",)).get_content()

    def html_text(pattern: str) -> str:
        found = re.search(pattern, body_html, re.S)
        return " ".join(html.unescape(re.sub(r"<[^>]+>", "", found.group(1))).split())

    headline = html_text(r"font-size:24px[^>]*>(.*?)</td>")
    footer = html_text(r"(Ви отримали цей лист.*?партнером\.)")
    files = [p.get_filename() for p in msg.iter_attachments()]
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    width, height = 1600, 1400
    img = Image.new("RGB", (width, height), "#eef1ee")
    d = ImageDraw.Draw(img)
    # шапка почтового клиента
    d.rectangle([0, 0, width, 210], fill="white")
    d.text((60, 34), str(msg["Subject"]), font=font("sans", 30), fill="#202124")
    d.ellipse([60, 96, 112, 148], fill="#1f6f4a")
    d.text((86, 122), "З", font=font("sans-b", 26), fill="white", anchor="mm")
    d.text((128, 98), str(msg["From"].addresses[0].display_name), font=font("sans-b", 19), fill="#202124")
    d.text(
        (128 + d.textlength(msg["From"].addresses[0].display_name + "  ", font=font("sans-b", 19)), 99),
        f"<{msg['From'].addresses[0].addr_spec}>",
        font=font("sans", 17),
        fill="#5f6368",
    )
    d.text((128, 126), f"кому: {msg['To']}", font=font("sans", 17), fill="#5f6368")
    unsub = "Отписаться"
    uw = d.textlength(unsub, font=font("sans", 17))
    d.rounded_rectangle([width - 100 - uw, 100, width - 60, 136], 18, outline="#dadce0", width=2)
    d.text((width - 80 - uw, 118), unsub, font=font("sans", 17), fill="#1a73e8", anchor="lm")
    x = 128
    for name in files:
        w = d.textlength(name, font=font("sans", 16)) + 64
        d.rounded_rectangle([x, 160, x + w, 196], 6, outline="#dadce0", width=2)
        d.rectangle([x + 10, 168, x + 30, 188], fill="#d93025")
        d.text((x + 20, 178), "PDF", font=font("sans-b", 8), fill="white", anchor="mm")
        d.text((x + 40, 178), name, font=font("sans", 16), fill="#3c4043", anchor="lm")
        x += w + 14
    # тело как в HTML-шаблоне
    left, card_w = 360, 880
    y0 = 250
    d.rectangle([left, y0, left + card_w, height], fill="white")
    d.rectangle([left, y0, left + card_w, y0 + 8], fill="#1f6f4a")
    pad = left + 48
    y = y0 + 40
    d.text((pad, y), msg["From"].addresses[0].display_name.upper(), font=font("serif", 15), fill="#1f6f4a")
    y += 36
    for line in wrap(d, headline, font("serif-b", 28), card_w - 96):
        d.text((pad, y), line, font=font("serif-b", 28), fill="#1d2a24")
        y += 40
    y += 14
    body_f = font("serif", 19)
    for para in paragraphs[:-1]:
        if para.startswith("Каталог:"):
            y += 6
            bw = d.textlength("Переглянути каталог", font=body_f) + 48
            d.rectangle([pad, y, pad + bw, y + 48], fill="#1f6f4a")
            d.text((pad + 24, y + 24), "Переглянути каталог", font=body_f, fill="white", anchor="lm")
            y += 76
            continue
        if para.startswith("Відписатися"):
            continue
        for raw in para.splitlines():
            bullet = raw.startswith("- ")
            content = raw[2:] if bullet else raw
            for j, line in enumerate(wrap(d, content, body_f, card_w - 96 - (24 if bullet else 0))):
                if bullet and j == 0:
                    d.text((pad + 4, y), "•", font=body_f, fill="#1d2a24")
                d.text((pad + (24 if bullet else 0), y), line, font=body_f, fill="#1d2a24")
                y += 30
        y += 16
    # подвал с отпиской
    fy = y + 10
    d.rectangle([left, fy, left + card_w, fy + 74], fill="#f8f6f1")
    foot = font("serif", 15)
    d.text((pad, fy + 18), footer, font=foot, fill="#6b7a72")
    d.text((pad, fy + 42), "Відписатися від розсилки", font=foot, fill="#6b7a72")
    lw = d.textlength("Відписатися від розсилки", font=foot)
    d.line([pad, fy + 61, pad + lw, fy + 61], fill="#6b7a72")
    d.rectangle([0, fy + 74, width, height], fill="#eef1ee")
    save(img.crop((0, 0, width, fy + 74 + 40)), out / "letter.png")


# ---------- страницы отписки ----------


def page_parts(path: Path) -> tuple[str, list[str], bool]:
    src = path.read_text(encoding="utf-8")
    title = html.unescape(re.search(r"<h1>(.*?)</h1>", src).group(1))
    paras = [html.unescape(re.sub(r"<[^>]+>", "", p)) for p in re.findall(r"<p>(.*?)</p>", src)]
    return title, paras, "<button" in src


def render_unsubscribe(confirm: Path, done: Path, out: Path):
    width, height = 1600, 480
    img = Image.new("RGB", (width, height), "#dfe3df")
    d = ImageDraw.Draw(img)
    for i, (path, url) in enumerate([(confirm, "GET  /u/b2tzYW5h…"), (done, "POST /u/b2tzYW5h…")]):
        x0 = 40 + i * 780
        d.rounded_rectangle([x0, 40, x0 + 740, height - 40], 12, fill="#f4f1ea")
        d.rectangle([x0, 40, x0 + 740, 92], fill="#e8eaed")
        d.rounded_rectangle([x0 + 20, 52, x0 + 720, 82], 14, fill="white")
        d.text((x0 + 40, 67), url, font=font("mono", 15), fill="#5f6368", anchor="lm")
        title, paras, button = page_parts(path)
        cx0, cy0 = x0 + 90, 140
        d.rectangle([cx0, cy0, cx0 + 560, cy0 + 240], fill="white")
        d.rectangle([cx0, cy0, cx0 + 560, cy0 + 7], fill="#1f6f4a")
        d.text((cx0 + 40, cy0 + 40), title, font=font("serif-b", 25), fill="#1d2a24")
        y = cy0 + 96
        for p in paras:
            for line in wrap(d, p, font("serif", 18), 480):
                d.text((cx0 + 40, y), line, font=font("serif", 18), fill="#1d2a24")
                y += 28
        if button:
            y += 18
            d.rectangle([cx0 + 40, y, cx0 + 220, y + 44], fill="#1f6f4a")
            d.text((cx0 + 130, y + 22), "Відписатися", font=font("serif", 18), fill="white", anchor="mm")
    save(img, out / "unsubscribe.png")


def main():
    demo, docs = Path(sys.argv[1]), Path(sys.argv[2])
    docs.mkdir(parents=True, exist_ok=True)
    render_run(demo / "demo.log", docs)
    render_table(demo / "recipients.xlsx", docs)
    render_letter(sorted((demo / "outbox").glob("*.eml"))[0], docs)
    render_unsubscribe(demo / "unsubscribe_confirm.html", demo / "unsubscribe_done.html", docs)
    print("готово:", ", ".join(p.name for p in sorted(docs.glob("*.png"))))


if __name__ == "__main__":
    main()
