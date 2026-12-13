"""Ссылка отписки и маленький веб-сервер, который её обрабатывает.

В ссылке лежит адрес и подпись HMAC, поэтому подделать отписку чужого адреса нельзя,
а хранить таблицу токенов не нужно. Ссылку из заголовка List-Unsubscribe почтовые
клиенты (Gmail, Apple Mail) открывают кнопкой «Отписаться» прямо в интерфейсе (RFC 8058).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
from collections.abc import Callable


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def make_token(email: str, secret: str) -> str:
    email = email.strip().lower()
    sig = hmac.new(secret.encode(), email.encode(), hashlib.sha256).digest()[:12]
    return f"{_b64(email.encode())}.{_b64(sig)}"


def read_token(token: str, secret: str) -> str | None:
    """Адрес из токена или None, если подпись не сходится."""
    try:
        raw_email, raw_sig = token.split(".", 1)
        email = _unb64(raw_email).decode()
        sig = _unb64(raw_sig)
    except (ValueError, UnicodeDecodeError):
        return None
    good = hmac.new(secret.encode(), email.encode(), hashlib.sha256).digest()[:12]
    return email if hmac.compare_digest(sig, good) else None


def unsubscribe_url(base_url: str, email: str, secret: str) -> str:
    return f"{base_url.rstrip('/')}/u/{make_token(email, secret)}"


PAGE = """<!doctype html><html lang="uk"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>
body{{font-family:Georgia,serif;background:#f4f1ea;color:#1d2a24;display:flex;
min-height:100vh;align-items:center;justify-content:center;margin:0}}
main{{background:#fff;max-width:420px;padding:36px 40px;border-top:6px solid #1f6f4a}}
h1{{font-size:22px;margin:0 0 12px}}p{{line-height:1.5}}
button{{font:inherit;background:#1f6f4a;color:#fff;border:0;padding:10px 22px;cursor:pointer}}
</style></head><body><main><h1>{title}</h1>{body}</main></body></html>"""


def make_app(secret: str, on_unsubscribe: Callable[[str], None], sender_name: str = ""):
    """WSGI-приложение. GET показывает кнопку, POST отписывает.

    Отписка только по POST: почтовые сканеры ссылок открывают GET сами,
    и человек не должен отписаться от того, что антивирус проверил письмо.
    """

    who = html.escape(sender_name) if sender_name else "нас"

    def app(environ, start_response):
        path = environ.get("PATH_INFO", "")
        method = environ.get("REQUEST_METHOD", "GET").upper()

        def respond(status: str, title: str, body: str):
            page = PAGE.format(title=html.escape(title), body=body).encode()
            start_response(
                status,
                [("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(page)))],
            )
            return [page]

        if path == "/health":
            start_response("200 OK", [("Content-Type", "text/plain")])
            return [b"ok"]
        if not path.startswith("/u/"):
            return respond("404 Not Found", "Сторінку не знайдено", "")
        token = path[3:]
        email = read_token(token, secret)
        if email is None:
            return respond(
                "400 Bad Request",
                "Посилання недійсне",
                "<p>Можливо, його скопійовано не повністю. Просто дайте відповідь на лист "
                "словом «відписатися».</p>",
            )
        if method == "GET":
            return respond(
                "200 OK",
                "Відписатися від розсилки?",
                f"<p>Адреса <b>{html.escape(email)}</b> більше не отримуватиме "
                f"листів від {who}.</p>"
                '<form method="post"><button type="submit">Відписатися</button></form>',
            )
        if method == "POST":
            size = int(environ.get("CONTENT_LENGTH") or 0)
            # RFC 8058: почтовый клиент шлёт List-Unsubscribe=One-Click, форма шлёт пустое
            # тело. Отписываем в обоих случаях, тело только дочитываем.
            if size:
                environ["wsgi.input"].read(size)
            on_unsubscribe(email)
            return respond(
                "200 OK",
                "Ви відписалися",
                f"<p>Адресу <b>{html.escape(email)}</b> прибрано з розсилки. Більше листів не буде.</p>",
            )
        return respond("405 Method Not Allowed", "Метод не підтримується", "")

    return app


def serve(app, host: str, port: int):
    """Запуск на встроенном WSGI-сервере. За nginx/Caddy с HTTPS в бою."""
    from wsgiref.simple_server import WSGIRequestHandler, make_server

    class QuietHandler(WSGIRequestHandler):
        def log_message(self, fmt, *args):  # без шума в консоли
            pass

    return make_server(host, port, app, handler_class=QuietHandler)
