"""Шаблоны писем на Jinja2: тема, HTML-версия и текстовая версия."""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from pathlib import Path

from jinja2 import (
    Environment,
    FileSystemLoader,
    StrictUndefined,
    TemplateNotFound,
    TemplateSyntaxError,
    UndefinedError,
    select_autoescape,
)


class TemplateProblem(Exception):
    """Письмо для этой строки собрать нельзя (нет поля, ошибка в шаблоне)."""


class _TextExtractor(HTMLParser):
    """Простая текстовая версия из HTML, если letter.txt не задан."""

    BLOCK = {"p", "div", "br", "tr", "h1", "h2", "h3", "h4", "li", "table"}

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.href: str | None = None
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"style", "script", "head"}:
            self.skip += 1
        if tag in self.BLOCK:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")
        if tag == "a":
            self.href = dict(attrs).get("href")

    def handle_endtag(self, tag):
        if tag in {"style", "script", "head"} and self.skip:
            self.skip -= 1
        if tag == "a" and self.href:
            self.parts.append(f" ({self.href})")
            self.href = None
        if tag in {"p", "h1", "h2", "h3", "table"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(re.sub(r"\s+", " ", data))


def html_to_text(source: str) -> str:
    parser = _TextExtractor()
    parser.feed(source)
    text = html.unescape("".join(parser.parts))
    lines = [line.strip() for line in text.splitlines()]
    text = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


class LetterTemplates:
    def __init__(self, template_dir: Path, subject: str, html_name: str, text_name: str):
        self.env = Environment(
            loader=FileSystemLoader(str(template_dir)),
            undefined=StrictUndefined,
            autoescape=select_autoescape(["html", "htm"]),
            keep_trailing_newline=True,
        )
        # Тема без автоэкранирования: это не HTML.
        self.subject_env = Environment(undefined=StrictUndefined, autoescape=False)
        try:
            self.subject = self.subject_env.from_string(subject)
            self.html = self.env.get_template(html_name)
        except TemplateNotFound as exc:
            raise TemplateProblem(f"Нет файла шаблона {template_dir / exc.name}") from exc
        except TemplateSyntaxError as exc:
            raise TemplateProblem(f"Ошибка в шаблоне, строка {exc.lineno}: {exc.message}") from exc
        self.text = None
        if text_name and (template_dir / text_name).exists():
            self.text = Environment(
                loader=FileSystemLoader(str(template_dir)),
                undefined=StrictUndefined,
                autoescape=False,
                keep_trailing_newline=True,
            ).get_template(text_name)

    def render(self, context: dict) -> tuple[str, str, str]:
        """Возвращает (тема, html, текст)."""
        try:
            subject = " ".join(self.subject.render(context).split())
            body_html = self.html.render(context)
            body_text = self.text.render(context) if self.text else html_to_text(body_html)
        except UndefinedError as exc:
            raise TemplateProblem(f"в шаблоне есть поле, которого нет в строке: {exc.message}") from exc
        if not subject:
            raise TemplateProblem("пустая тема письма")
        return subject, body_html, body_text
