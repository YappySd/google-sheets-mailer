"""Сборка письма: текст + HTML, вложения и заголовки отписки."""

from __future__ import annotations

import mimetypes
from dataclasses import dataclass
from email.message import EmailMessage
from email.policy import EmailPolicy
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path


class AttachmentProblem(Exception):
    pass


class MailPolicy(EmailPolicy):
    """Обычная политика email, но заголовки отписки не кодируются.

    Стандартная библиотека превращает длинную ссылку в =?utf-8?q?...?=, и тогда
    Gmail не видит кнопку «Отписаться». Здесь ссылки переносятся только по запятой.
    """

    RAW = {"list-unsubscribe", "list-unsubscribe-post"}

    def _raw(self, name, value) -> str:
        parts = [p.strip() for p in str(value).split(",") if p.strip()]
        return f"{name}: " + ("," + self.linesep + " ").join(parts) + self.linesep

    def fold(self, name, value):
        if name.lower() in self.RAW:
            return self._raw(name, value)
        return super().fold(name, value)

    def fold_binary(self, name, value):
        if name.lower() in self.RAW:
            return self._raw(name, value).encode("ascii")
        return super().fold_binary(name, value)


MAIL_POLICY = MailPolicy()


@dataclass
class Letter:
    to: str
    subject: str
    html: str
    text: str
    attachments: list[Path]
    unsubscribe_url: str = ""


def build_message(
    letter: Letter,
    *,
    from_email: str,
    from_name: str = "",
    reply_to: str = "",
    unsubscribe_mailto: str = "",
    max_attachments_mb: float = 20.0,
) -> EmailMessage:
    msg = EmailMessage(policy=MAIL_POLICY)
    msg["From"] = formataddr((from_name, from_email)) if from_name else from_email
    msg["To"] = letter.to
    msg["Subject"] = letter.subject
    msg["Date"] = formatdate(localtime=True)
    domain = from_email.rsplit("@", 1)[-1] or None
    msg["Message-ID"] = make_msgid(domain=domain)
    if reply_to:
        msg["Reply-To"] = reply_to

    targets = []
    if letter.unsubscribe_url:
        targets.append(f"<{letter.unsubscribe_url}>")
    if unsubscribe_mailto:
        targets.append(f"<mailto:{unsubscribe_mailto}?subject=unsubscribe>")
    if targets:
        msg["List-Unsubscribe"] = ", ".join(targets)
    if letter.unsubscribe_url:
        # Кнопка «Отписаться» в Gmail и Apple Mail одним нажатием (RFC 8058).
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"

    msg.set_content(letter.text)
    msg.add_alternative(letter.html, subtype="html")

    total = 0
    for path in letter.attachments:
        if not path.is_file():
            raise AttachmentProblem(f"нет файла вложения {path.name}")
        data = path.read_bytes()
        total += len(data)
        ctype, encoding = mimetypes.guess_type(path.name)
        if ctype is None or encoding is not None:
            ctype = "application/octet-stream"
        maintype, subtype = ctype.split("/", 1)
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=path.name)
    if total > max_attachments_mb * 1024 * 1024:
        raise AttachmentProblem(
            f"вложения весят {total / 1024 / 1024:.1f} МБ, лимит {max_attachments_mb:g} МБ"
        )
    return msg
