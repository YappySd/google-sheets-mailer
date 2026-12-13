"""Сам процесс рассылки: отбор строк, письмо, отправка, статус обратно в таблицу."""

from __future__ import annotations

import random
import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import Config
from .journal import Journal
from .message import AttachmentProblem, Letter, build_message
from .sheet import Row, SheetBackend
from .templates import LetterTemplates, TemplateProblem
from .transport import PreviewTransport, SendError
from .unsubscribe import unsubscribe_url

EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")


def is_valid_email(email: str) -> bool:
    if not EMAIL_RE.match(email):
        return False
    local, domain = email.rsplit("@", 1)
    if len(local) > 64 or ".." in email or local.startswith(".") or local.endswith("."):
        return False
    return all(part and not part.startswith("-") and not part.endswith("-") for part in domain.split("."))


def is_blacklisted(email: str, blacklist: set[str]) -> bool:
    domain = "@" + email.rsplit("@", 1)[-1]
    return email in blacklist or domain in blacklist


@dataclass
class Outcome:
    row: int
    email: str
    result: str  # sent | error | skipped | preview
    detail: str = ""


@dataclass
class Report:
    sent: int = 0
    errors: int = 0
    previewed: int = 0
    skipped: Counter = field(default_factory=Counter)
    remaining: int = 0
    stopped: str = ""
    daily_used: int = 0
    daily_limit: int = 0
    outcomes: list[Outcome] = field(default_factory=list)


class Campaign:
    def __init__(
        self,
        cfg: Config,
        sheet: SheetBackend,
        transport,
        journal: Journal,
        *,
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        uniform: Callable[[float, float], float] = random.uniform,
        log: Callable[[str], None] = print,
    ):
        self.cfg = cfg
        self.sheet = sheet
        self.transport = transport
        self.journal = journal
        self.tz = ZoneInfo(cfg.limits.timezone)
        self.clock = clock or (lambda: datetime.now(self.tz))
        self.sleep = sleep
        self.uniform = uniform
        self.log = log
        msg = cfg.message
        self.templates = LetterTemplates(
            cfg.path(msg.template_dir), msg.subject, msg.html_template, msg.text_template
        )

    # ---------- отбор строк ----------

    def _done_statuses(self) -> set[str]:
        s = self.cfg.statuses
        return {s.sent, s.unsubscribed, s.blacklisted, s.invalid, s.duplicate}

    def _attempts(self, row: Row) -> int:
        try:
            return int(float(row.get(self.cfg.columns.attempts) or 0))
        except ValueError:
            return 0

    def select(self, rows: list[Row], blacklist: set[str], *, write: bool) -> list[Row]:
        """Строки к отправке. Попутно помечает неверные адреса, дубли и стоп-лист."""
        col, st = self.cfg.columns, self.cfg.statuses
        done = self._done_statuses()
        seen: set[str] = set()
        queue: list[Row] = []
        report = self.report

        for row in rows:
            email = row.get(col.email).lower()
            status = row.get(col.status)
            first_time = email not in seen
            if email:
                seen.add(email)
            if status in done:
                report.skipped["уже обработаны"] += 1
                continue
            mark = None
            if not email:
                mark, why = st.invalid, "пустой адрес"
            elif not is_valid_email(email):
                mark, why = st.invalid, "адрес с ошибкой"
            elif not first_time:
                mark, why = st.duplicate, "адрес уже есть выше"
            elif is_blacklisted(email, blacklist):
                mark, why = st.blacklisted, "в стоп-листе"
            if mark:
                report.skipped[why] += 1
                report.outcomes.append(Outcome(row.number, email, "skipped", why))
                if write:
                    self._update(row, {col.status: mark, col.error: why})
                continue
            known = self.journal.find(self.cfg.campaign, email)
            if known:
                # Письмо ушло, но статус в таблицу тогда не записался.
                report.skipped["уже отправлены (по журналу)"] += 1
                if write:
                    self._update(
                        row,
                        {
                            col.status: st.sent,
                            col.sent_at: known[1],
                            col.message_id: known[0],
                            col.error: "",
                        },
                    )
                continue
            if status == st.error and self._attempts(row) >= self.cfg.limits.max_attempts:
                report.skipped["исчерпаны попытки"] += 1
                continue
            queue.append(row)
        return queue

    # ---------- письмо ----------

    def context(self, row: Row) -> dict:
        email = row.get(self.cfg.columns.email).lower()
        ctx = {
            "row": dict(row.values),
            "email": email,
            "sender_name": self.cfg.message.from_name,
            "today": self.clock().strftime("%d.%m.%Y"),
            "unsubscribe_url": "",
        }
        own = self._own_attachment_names(row)
        ctx["own_attachments"] = own
        ctx["attachments"] = [Path(p).name for p in self.cfg.message.attachments] + own
        for alias, column in self.cfg.fields.items():
            ctx[alias] = row.get(column)
        u = self.cfg.unsubscribe
        if u.base_url and u.secret:
            ctx["unsubscribe_url"] = unsubscribe_url(u.base_url, email, u.secret)
        return ctx

    def _own_attachment_names(self, row: Row) -> list[str]:
        raw = row.get(self.cfg.columns.attachments)
        return [n.strip() for n in re.split(r"[;,\n]", raw) if n.strip()]

    def attachments(self, row: Row) -> list[Path]:
        msg = self.cfg.message
        paths = [self.cfg.path(p) for p in msg.attachments]
        folder = self.cfg.path(msg.attachments_dir)
        paths += [folder / name for name in self._own_attachment_names(row)]
        return paths

    def build(self, row: Row):
        ctx = self.context(row)
        subject, body_html, body_text = self.templates.render(ctx)
        m = self.cfg.message
        letter = Letter(
            to=ctx["email"],
            subject=subject,
            html=body_html,
            text=body_text,
            attachments=self.attachments(row),
            unsubscribe_url=ctx["unsubscribe_url"],
        )
        return build_message(
            letter,
            from_email=m.from_email,
            from_name=m.from_name,
            reply_to=m.reply_to,
            unsubscribe_mailto=self.cfg.unsubscribe.mailto,
            max_attachments_mb=m.max_attachments_mb,
        )

    # ---------- запуск ----------

    def _update(self, row: Row, values: dict[str, str]) -> bool:
        try:
            self.sheet.update_row(row.number, values)
            return True
        except Exception as exc:  # таблица недоступна: журнал подстрахует
            self.log(f"   ! не записал статус в строку {row.number}: {exc}")
            return False

    def run(self, *, preview: bool = False, limit: int | None = None) -> Report:
        cfg, col, st, lim = self.cfg, self.cfg.columns, self.cfg.statuses, self.cfg.limits
        self.report = report = Report(daily_limit=lim.daily_limit)
        if not preview:
            self.sheet.ensure_columns(col.service_columns())
        rows = self.sheet.read_rows()
        blacklist = {e.lower() for e in self.sheet.read_blacklist()}
        queue = self.select(rows, blacklist, write=not preview)

        now = self.clock()
        used = self.journal.sent_today(cfg.message.from_email, now.date())
        report.daily_used = used
        allowed = len(queue) if preview else max(lim.daily_limit - used, 0)
        for cap in (lim.per_run_limit, limit or 0):
            if cap:
                allowed = min(allowed, cap)

        self.log(
            f"Строк в таблице: {len(rows)}, к отправке: {len(queue)}, "
            f"сегодня уже отправлено {used} из {lim.daily_limit}"
        )
        if not preview and allowed == 0 and queue:
            report.stopped = "дневной лимит исчерпан"
            report.remaining = len(queue)
            self.log("Дневной лимит исчерпан, продолжу в следующий запуск.")
            return report

        done = 0
        try:
            for row in queue:
                if done >= allowed:
                    report.stopped = "достигнут лимит"
                    break
                email = row.get(col.email).lower()
                attempts = self._attempts(row) + 1
                try:
                    msg = self.build(row)
                except (TemplateProblem, AttachmentProblem) as exc:
                    report.errors += 1
                    report.outcomes.append(Outcome(row.number, email, "error", str(exc)))
                    self.log(f"   x строка {row.number} {email}: {exc}")
                    if not preview:
                        self._update(
                            row, {col.status: st.error, col.error: str(exc), col.attempts: str(attempts)}
                        )
                    continue

                if preview:
                    self.transport.save(msg, f"{row.number:04d}_{email}")
                    report.previewed += 1
                    report.outcomes.append(Outcome(row.number, email, "preview", msg["Subject"]))
                    done += 1
                    continue

                if done:
                    pause = self.uniform(lim.delay_min, lim.delay_max)
                    if lim.batch_size and done % lim.batch_size == 0:
                        pause += lim.batch_pause
                    self.sleep(pause)
                try:
                    message_id = self.transport.send(msg)
                except SendError as exc:
                    if exc.kind == "fatal":
                        report.stopped = str(exc)
                        self.log(f"Остановка: {exc}")
                        break
                    report.errors += 1
                    report.outcomes.append(Outcome(row.number, email, "error", str(exc)))
                    final = attempts if exc.kind == "temporary" else lim.max_attempts
                    self.log(f"   x строка {row.number} {email}: {exc}")
                    self._update(row, {col.status: st.error, col.error: str(exc), col.attempts: str(final)})
                    continue

                when = self.clock()
                self.journal.record(cfg.campaign, cfg.message.from_email, email, message_id, when)
                done += 1
                report.sent += 1
                report.outcomes.append(Outcome(row.number, email, "sent", msg["Subject"]))
                self.log(f"   > строка {row.number} {email}")
                self._update(
                    row,
                    {
                        col.status: st.sent,
                        col.sent_at: when.strftime("%Y-%m-%d %H:%M:%S"),
                        col.message_id: message_id,
                        col.error: "",
                        col.attempts: str(attempts),
                    },
                )
        finally:
            self.transport.close()

        handled = {o.row for o in report.outcomes if o.result in {"sent", "preview", "error"}}
        report.remaining = sum(1 for r in queue if r.number not in handled)
        report.daily_used = used + report.sent
        return report


def preview_transport(cfg: Config, folder: str | Path = "out/preview") -> PreviewTransport:
    return PreviewTransport(cfg.path(str(folder)))


def mark_unsubscribed(cfg: Config, sheet: SheetBackend, email: str, when: datetime) -> int:
    """Адрес в стоп-лист и статус «отписался» во всех его строках. Возвращает число строк."""
    email = email.strip().lower()
    col = cfg.columns
    if email not in {e.lower() for e in sheet.read_blacklist()}:
        sheet.add_to_blacklist(email, "ссылка отписки в письме", when)
    sheet.ensure_columns(col.service_columns())
    count = 0
    for row in sheet.read_rows():
        if row.get(col.email).lower() == email:
            sheet.update_row(row.number, {col.status: cfg.statuses.unsubscribed, col.error: ""})
            count += 1
    return count
