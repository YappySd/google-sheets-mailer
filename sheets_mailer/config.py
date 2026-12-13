"""Настройки рассылки: TOML-файл плюс секреты из переменных окружения (.env)."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(Exception):
    """Ошибка в настройках, которую человек может исправить сам."""


@dataclass
class SheetConfig:
    backend: str = "google"  # google | xlsx
    spreadsheet_id: str = ""
    worksheet: str = "Получатели"
    blacklist_worksheet: str = "Стоп-лист"
    credentials_file: str = "service_account.json"
    xlsx_path: str = ""


@dataclass
class ColumnsConfig:
    email: str = "Email"
    attachments: str = "Вложение"
    status: str = "Статус"
    sent_at: str = "Отправлено"
    message_id: str = "Message-ID"
    error: str = "Ошибка"
    attempts: str = "Попыток"

    def service_columns(self) -> list[str]:
        return [self.status, self.sent_at, self.message_id, self.error, self.attempts]


@dataclass
class StatusesConfig:
    sent: str = "отправлено"
    error: str = "ошибка"
    unsubscribed: str = "отписался"
    blacklisted: str = "стоп-лист"
    invalid: str = "неверный адрес"
    duplicate: str = "дубль"


@dataclass
class MessageConfig:
    from_email: str = ""
    from_name: str = ""
    reply_to: str = ""
    subject: str = ""
    template_dir: str = "templates"
    html_template: str = "letter.html"
    text_template: str = "letter.txt"
    attachments: list[str] = field(default_factory=list)
    attachments_dir: str = "files"
    max_attachments_mb: float = 20.0


@dataclass
class TransportConfig:
    kind: str = "smtp"  # smtp | gmail
    host: str = "smtp.gmail.com"
    port: int = 587
    security: str = "starttls"  # starttls | ssl | none
    username: str = ""
    password: str = ""
    timeout: float = 30.0
    gmail_token_file: str = "gmail_token.json"


@dataclass
class LimitsConfig:
    daily_limit: int = 400
    per_run_limit: int = 0  # 0 = без ограничения
    delay_min: float = 8.0
    delay_max: float = 20.0
    batch_size: int = 50
    batch_pause: float = 120.0
    max_attempts: int = 3
    timezone: str = "Europe/Kyiv"


@dataclass
class UnsubscribeConfig:
    base_url: str = ""
    mailto: str = ""
    secret: str = ""
    host: str = "0.0.0.0"
    port: int = 8080


@dataclass
class Config:
    campaign: str = "default"
    sheet: SheetConfig = field(default_factory=SheetConfig)
    columns: ColumnsConfig = field(default_factory=ColumnsConfig)
    statuses: StatusesConfig = field(default_factory=StatusesConfig)
    message: MessageConfig = field(default_factory=MessageConfig)
    transport: TransportConfig = field(default_factory=TransportConfig)
    limits: LimitsConfig = field(default_factory=LimitsConfig)
    unsubscribe: UnsubscribeConfig = field(default_factory=UnsubscribeConfig)
    fields: dict[str, str] = field(default_factory=dict)
    journal_path: str = "data/journal.sqlite3"
    base_dir: Path = field(default_factory=Path.cwd)

    def path(self, value: str) -> Path:
        """Путь из конфига считается от папки, где лежит сам конфиг."""
        p = Path(value).expanduser()
        return p if p.is_absolute() else self.base_dir / p

    def validate(self, *, sending: bool = True) -> None:
        problems: list[str] = []
        if self.sheet.backend not in {"google", "xlsx"}:
            problems.append("sheet.backend должен быть google или xlsx")
        if self.sheet.backend == "google" and not self.sheet.spreadsheet_id:
            problems.append("не задан sheet.spreadsheet_id (ID из адреса таблицы)")
        if self.sheet.backend == "xlsx" and not self.sheet.xlsx_path:
            problems.append("не задан sheet.xlsx_path")
        if not self.message.from_email:
            problems.append("не задан message.from_email")
        if not self.message.subject:
            problems.append("не задана тема письма message.subject")
        if self.transport.kind not in {"smtp", "gmail"}:
            problems.append("transport.kind должен быть smtp или gmail")
        if self.transport.security not in {"starttls", "ssl", "none"}:
            problems.append("transport.security: starttls, ssl или none")
        lim = self.limits
        if lim.delay_min < 0 or lim.delay_max < lim.delay_min:
            problems.append("limits: нужно 0 <= delay_min <= delay_max")
        if lim.daily_limit < 1:
            problems.append("limits.daily_limit должен быть больше нуля")
        if lim.max_attempts < 1:
            problems.append("limits.max_attempts должен быть больше нуля")
        if self.unsubscribe.base_url and not self.unsubscribe.secret:
            problems.append("для ссылки отписки нужен секрет UNSUBSCRIBE_SECRET в .env")
        if (
            sending
            and self.transport.kind == "smtp"
            and self.transport.host
            not in {
                "localhost",
                "127.0.0.1",
            }
        ):
            if not self.transport.username or not self.transport.password:
                problems.append("для SMTP нужны SMTP_USERNAME и SMTP_PASSWORD в .env")
        if problems:
            raise ConfigError("Проверьте настройки:\n- " + "\n- ".join(problems))


def load_dotenv(path: Path) -> None:
    """Минимальный разбор .env, чтобы не тянуть лишнюю зависимость."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


def _fill(obj, data: dict, section: str) -> None:
    for key, value in data.items():
        if not hasattr(obj, key):
            raise ConfigError(f"Неизвестный параметр {section}.{key}")
        setattr(obj, key, value)


def config_from_dict(data: dict, base_dir: Path | None = None) -> Config:
    cfg = Config(base_dir=base_dir or Path.cwd())
    sections = {
        "sheet": cfg.sheet,
        "columns": cfg.columns,
        "statuses": cfg.statuses,
        "message": cfg.message,
        "transport": cfg.transport,
        "limits": cfg.limits,
        "unsubscribe": cfg.unsubscribe,
    }
    for key, value in data.items():
        if key in sections:
            _fill(sections[key], value, key)
        elif key == "fields":
            cfg.fields = {str(k): str(v) for k, v in value.items()}
        elif key in {"campaign", "journal_path"}:
            setattr(cfg, key, value)
        else:
            raise ConfigError(f"Неизвестный раздел или параметр: {key}")

    env = os.environ
    cfg.transport.username = env.get("SMTP_USERNAME", cfg.transport.username)
    cfg.transport.password = env.get("SMTP_PASSWORD", cfg.transport.password)
    cfg.unsubscribe.secret = env.get("UNSUBSCRIBE_SECRET", cfg.unsubscribe.secret)
    cfg.sheet.credentials_file = env.get("GOOGLE_SERVICE_ACCOUNT_FILE", cfg.sheet.credentials_file)
    return cfg


def load_config(path: str | Path) -> Config:
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"Нет файла настроек {path}. Скопируйте config.example.toml в config.toml")
    load_dotenv(path.parent / ".env")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Ошибка в {path}: {exc}") from exc
    return config_from_dict(data, base_dir=path.resolve().parent)
