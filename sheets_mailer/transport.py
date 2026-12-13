"""Отправка писем: SMTP, Gmail API или сохранение в файлы для предпросмотра."""

from __future__ import annotations

import base64
import re
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path

from .config import Config


class SendError(Exception):
    """kind:
    recipient — адрес отклонён навсегда, повторять бессмысленно;
    temporary — временная ошибка, строку попробуем в следующий раз;
    fatal — дальше слать нельзя (пароль, дневная квота сервиса), запуск останавливается.
    """

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


QUOTA_HINTS = re.compile(r"5\.4\.5|quota|limit exceeded|too many|rate limit", re.I)


def _smtp_text(exc: smtplib.SMTPResponseException) -> str:
    raw = exc.smtp_error
    text = raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw)
    return f"{exc.smtp_code} {' '.join(text.split())}"


class SmtpTransport:
    def __init__(
        self,
        host: str,
        port: int,
        security: str = "starttls",
        username: str = "",
        password: str = "",
        timeout: float = 30.0,
    ):
        self.host, self.port, self.security = host, port, security
        self.username, self.password, self.timeout = username, password, timeout
        self.conn: smtplib.SMTP | None = None

    @classmethod
    def from_config(cls, cfg: Config) -> SmtpTransport:
        t = cfg.transport
        return cls(t.host, t.port, t.security, t.username, t.password, t.timeout)

    def _connect(self) -> smtplib.SMTP:
        try:
            if self.security == "ssl":
                conn = smtplib.SMTP_SSL(
                    self.host, self.port, timeout=self.timeout, context=ssl.create_default_context()
                )
            else:
                conn = smtplib.SMTP(self.host, self.port, timeout=self.timeout)
                if self.security == "starttls":
                    conn.starttls(context=ssl.create_default_context())
            if self.username:
                conn.login(self.username, self.password)
        except smtplib.SMTPAuthenticationError as exc:
            raise SendError(
                "fatal",
                "почтовый сервер не принял логин или пароль. Для Gmail нужен пароль приложения, "
                f"а не обычный пароль ({_smtp_text(exc)})",
            ) from exc
        except (OSError, smtplib.SMTPException) as exc:
            raise SendError("fatal", f"нет соединения с {self.host}:{self.port}: {exc}") from exc
        return conn

    def send(self, msg: EmailMessage) -> str:
        for attempt in (1, 2):
            if self.conn is None:
                self.conn = self._connect()
            try:
                refused = self.conn.send_message(msg)
            except smtplib.SMTPRecipientsRefused as exc:
                code, text = next(iter(exc.recipients.values()))
                text = text.decode(errors="replace") if isinstance(text, bytes) else str(text)
                kind = "recipient" if code >= 500 else "temporary"
                raise SendError(kind, f"адрес отклонён: {code} {' '.join(text.split())}") from exc
            except (smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as exc:
                text = _smtp_text(exc)
                if QUOTA_HINTS.search(text):
                    raise SendError("fatal", f"почтовый сервис ограничил отправку: {text}") from exc
                kind = "recipient" if exc.smtp_code >= 500 else "temporary"
                raise SendError(kind, f"сервер отказал: {text}") from exc
            except smtplib.SMTPServerDisconnected:
                self.conn = None
                if attempt == 2:
                    raise SendError("temporary", "сервер разорвал соединение") from None
                continue
            except smtplib.SMTPResponseException as exc:
                text = _smtp_text(exc)
                if exc.smtp_code == 421 or QUOTA_HINTS.search(text):
                    self.close()
                    raise SendError("fatal", f"почтовый сервис ограничил отправку: {text}") from exc
                raise SendError("temporary", text) from exc
            except OSError as exc:
                self.conn = None
                if attempt == 2:
                    raise SendError("temporary", f"сетевая ошибка: {exc}") from exc
                continue
            if refused:
                code, text = next(iter(refused.values()))
                raise SendError("recipient", f"адрес отклонён: {code}")
            return msg["Message-ID"]
        raise SendError("temporary", "не удалось отправить")  # pragma: no cover

    def close(self):
        if self.conn is not None:
            try:
                self.conn.quit()
            except (OSError, smtplib.SMTPException):
                pass
            self.conn = None


class GmailApiTransport:
    """Отправка через Gmail API от имени пользователя (OAuth-токен).

    Лимиты Google: около 500 писем в сутки для обычного Gmail и 2000 для Google Workspace.
    """

    URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"

    def __init__(self, session):
        self.session = session

    @classmethod
    def from_config(cls, cfg: Config) -> GmailApiTransport:
        from google.auth.transport.requests import AuthorizedSession, Request
        from google.oauth2.credentials import Credentials

        token = cfg.path(cfg.transport.gmail_token_file)
        if not token.exists():
            raise SendError("fatal", "нет токена Gmail. Выполните: python -m sheets_mailer gmail-auth")
        creds = Credentials.from_authorized_user_file(str(token), GMAIL_SCOPES)
        if not creds.valid and creds.refresh_token:
            creds.refresh(Request())
            token.write_text(creds.to_json(), encoding="utf-8")
        return cls(AuthorizedSession(creds))

    def send(self, msg: EmailMessage) -> str:
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        try:
            resp = self.session.post(self.URL, json={"raw": raw}, timeout=60)
        except OSError as exc:
            raise SendError("temporary", f"сетевая ошибка: {exc}") from exc
        if resp.status_code == 200:
            return msg["Message-ID"]
        try:
            err = resp.json().get("error", {})
        except ValueError:
            err = {}
        text = err.get("message") or resp.text[:200]
        reasons = {e.get("reason", "") for e in err.get("errors", [])}
        if resp.status_code in {401} or reasons & {"dailyLimitExceeded", "quotaExceeded"}:
            raise SendError("fatal", f"Gmail API: {text}")
        if resp.status_code == 429 or resp.status_code >= 500 or "userRateLimitExceeded" in reasons:
            raise SendError("temporary", f"Gmail API: {text}")
        if resp.status_code == 400:
            raise SendError("recipient", f"Gmail API: {text}")
        raise SendError("fatal", f"Gmail API {resp.status_code}: {text}")

    def close(self):
        pass


GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.send"]


class PreviewTransport:
    """Ничего не отправляет: кладёт письма в папку как .eml и .html."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.saved: list[Path] = []

    def save(self, msg: EmailMessage, name: str) -> Path:
        safe = re.sub(r"[^\w.@-]+", "_", name)
        eml = self.folder / f"{safe}.eml"
        eml.write_bytes(bytes(msg))
        html_part = msg.get_body(("html",))
        if html_part is not None:
            (self.folder / f"{safe}.html").write_text(html_part.get_content(), encoding="utf-8")
        self.saved.append(eml)
        return eml

    def close(self):
        pass


def make_transport(cfg: Config):
    if cfg.transport.kind == "gmail":
        return GmailApiTransport.from_config(cfg)
    return SmtpTransport.from_config(cfg)
