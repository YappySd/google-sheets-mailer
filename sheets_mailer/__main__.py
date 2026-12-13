"""Командная строка.

python -m sheets_mailer preview          письма в папку, без отправки
python -m sheets_mailer send             отправка с лимитами и паузами
python -m sheets_mailer unsubscribe-server
python -m sheets_mailer gmail-auth --client-secret client_secret.json
python -m sheets_mailer demo             всё целиком на заглушках
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import Config, ConfigError, load_config


def _logger(cfg: Config | None):
    log_file = None
    if cfg is not None:
        path = cfg.path("logs/sheets-mailer.log")
        path.parent.mkdir(parents=True, exist_ok=True)
        log_file = path.open("a", encoding="utf-8")

    def log(line: str):
        stamp = datetime.now().strftime("%H:%M:%S")
        print(f"{stamp} {line}", flush=True)
        if log_file:
            log_file.write(f"{datetime.now():%Y-%m-%d} {stamp} {line}\n")
            log_file.flush()

    return log


def print_report(report, log, preview: bool = False) -> None:
    if preview:
        log(f"Готово писем для просмотра: {report.previewed}, ошибок: {report.errors}")
    else:
        log(
            f"Отправлено: {report.sent}, ошибок: {report.errors}, "
            f"осталось: {report.remaining}. За сегодня {report.daily_used} из {report.daily_limit}"
        )
    for reason, n in report.skipped.items():
        log(f"   пропущено ({reason}): {n}")
    if report.stopped and not preview:
        log(f"Остановлено: {report.stopped}")


def cmd_preview(args) -> int:
    from .campaign import Campaign, preview_transport
    from .journal import Journal
    from .sheet import open_sheet

    cfg = load_config(args.config)
    cfg.validate(sending=False)
    log = _logger(cfg)
    transport = preview_transport(cfg, args.out)
    journal = Journal(cfg.path(cfg.journal_path))
    report = Campaign(cfg, open_sheet(cfg), transport, journal, log=log).run(preview=True, limit=args.limit)
    for o in report.outcomes:
        if o.result != "preview":
            log(f"   строка {o.row} {o.email or '(пусто)'}: {o.detail}")
    print_report(report, log, preview=True)
    log(f"Письма лежат в {transport.folder}")
    return 0 if report.errors == 0 else 1


def cmd_send(args) -> int:
    from .campaign import Campaign
    from .journal import Journal
    from .sheet import open_sheet
    from .transport import make_transport

    cfg = load_config(args.config)
    cfg.validate()
    log = _logger(cfg)
    if not args.yes:
        answer = input(
            f"Отправить письма от {cfg.message.from_email} по таблице «{cfg.sheet.worksheet}»"
            f" (не больше {args.limit or cfg.limits.daily_limit})? [y/N] "
        )
        if answer.strip().lower() not in {"y", "yes", "д", "да"}:
            print("Отменено.")
            return 1
    journal = Journal(cfg.path(cfg.journal_path))
    report = Campaign(cfg, open_sheet(cfg), make_transport(cfg), journal, log=log).run(limit=args.limit)
    print_report(report, log)
    fatal = report.stopped and report.stopped not in {"достигнут лимит", "дневной лимит исчерпан"}
    return 2 if fatal else 0


def cmd_unsubscribe_server(args) -> int:
    from .campaign import mark_unsubscribed
    from .sheet import open_sheet
    from .unsubscribe import make_app, serve

    cfg = load_config(args.config)
    log = _logger(cfg)
    if not cfg.unsubscribe.secret:
        raise ConfigError("Задайте UNSUBSCRIBE_SECRET в .env")
    tz = ZoneInfo(cfg.limits.timezone)

    def on_unsubscribe(email: str):
        rows = mark_unsubscribed(cfg, open_sheet(cfg), email, datetime.now(tz))
        log(f"Отписка: {email} (строк в таблице: {rows})")

    host = args.host or cfg.unsubscribe.host
    port = args.port or cfg.unsubscribe.port
    server = serve(make_app(cfg.unsubscribe.secret, on_unsubscribe, cfg.message.from_name), host, port)
    log(f"Сервер отписки слушает http://{host}:{port}/u/<токен>")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def cmd_gmail_auth(args) -> int:
    from google_auth_oauthlib.flow import InstalledAppFlow

    from .transport import GMAIL_SCOPES

    cfg = load_config(args.config)
    flow = InstalledAppFlow.from_client_secrets_file(args.client_secret, GMAIL_SCOPES)
    creds = flow.run_local_server(port=0)
    token = cfg.path(cfg.transport.gmail_token_file)
    token.write_text(creds.to_json(), encoding="utf-8")
    print(f"Токен сохранён в {token}. Не публикуйте этот файл.")
    return 0


def cmd_demo(args) -> int:
    from .demo import run_demo

    return run_demo(Path(args.out))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sheets_mailer", description="Рассылка писем из Google Таблицы")
    parser.add_argument("-c", "--config", default="config.toml", help="файл настроек")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("preview", help="собрать письма в папку без отправки")
    p.add_argument("--limit", type=int, default=None, help="сколько писем собрать")
    p.add_argument("--out", default="out/preview", help="куда сложить письма")
    p.set_defaults(func=cmd_preview)

    p = sub.add_parser("send", help="отправить")
    p.add_argument("--limit", type=int, default=None, help="не больше N писем за запуск")
    p.add_argument("-y", "--yes", action="store_true", help="без вопроса (для планировщика)")
    p.set_defaults(func=cmd_send)

    p = sub.add_parser("unsubscribe-server", help="сервер для ссылки отписки")
    p.add_argument("--host", default=None)
    p.add_argument("--port", type=int, default=None)
    p.set_defaults(func=cmd_unsubscribe_server)

    p = sub.add_parser("gmail-auth", help="получить токен Gmail API")
    p.add_argument("--client-secret", default="client_secret.json")
    p.set_defaults(func=cmd_gmail_auth)

    p = sub.add_parser("demo", help="демо на заглушках, без настоящих писем")
    p.add_argument("--out", default="out/demo")
    p.set_defaults(func=cmd_demo)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 2
    except Exception as exc:
        from .sheet import SheetError
        from .templates import TemplateProblem
        from .transport import SendError

        if isinstance(exc, (SheetError, TemplateProblem, SendError)):
            print(f"Ошибка: {exc}", file=sys.stderr)
            return 2
        raise


if __name__ == "__main__":
    sys.exit(main())
