import pytest
from aiosmtpd.controller import Controller

from sheets_mailer.message import Letter, build_message
from sheets_mailer.transport import GmailApiTransport, SendError, SmtpTransport

from .conftest import free_port


class Handler:
    def __init__(self):
        self.got = []
        self.data_reply = "250 OK"

    async def handle_RCPT(self, server, session, envelope, address, opts):
        if address.startswith("nobody@"):
            return "550 5.1.1 No such user"
        if address.startswith("later@"):
            return "451 4.3.0 Try again later"
        envelope.rcpt_tos.append(address)
        return "250 OK"

    async def handle_DATA(self, server, session, envelope):
        if self.data_reply != "250 OK":
            return self.data_reply
        self.got.append(envelope.content)
        return "250 OK"


@pytest.fixture
def smtp():
    handler = Handler()
    port = free_port()
    ctl = Controller(handler, hostname="127.0.0.1", port=port)
    ctl.start()
    yield handler, SmtpTransport("127.0.0.1", port, security="none")
    ctl.stop()


def msg(to="ok@x.example"):
    return build_message(Letter(to, "Тема", "<p>Привіт</p>", "Привіт", []), from_email="me@shop.example")


def test_smtp_sends_and_reuses_connection(smtp):
    handler, t = smtp
    m1, m2 = msg(), msg()
    assert t.send(m1) == m1["Message-ID"]
    conn = t.conn
    t.send(m2)
    assert t.conn is conn and len(handler.got) == 2
    t.close()
    assert t.conn is None


def test_smtp_permanent_and_temporary_rejection(smtp):
    _, t = smtp
    with pytest.raises(SendError) as e:
        t.send(msg("nobody@x.example"))
    assert e.value.kind == "recipient" and "550" in str(e.value)
    with pytest.raises(SendError) as e:
        t.send(msg("later@x.example"))
    assert e.value.kind == "temporary"


def test_smtp_quota_stops_run(smtp):
    handler, t = smtp
    handler.data_reply = "550 5.4.5 Daily user sending quota exceeded"
    with pytest.raises(SendError) as e:
        t.send(msg())
    assert e.value.kind == "fatal"


def test_smtp_no_server():
    t = SmtpTransport("127.0.0.1", free_port(), security="none", timeout=2)
    with pytest.raises(SendError) as e:
        t.send(msg())
    assert e.value.kind == "fatal"


class FakeResp:
    def __init__(self, code, body=None):
        self.status_code = code
        self._body = body or {}
        self.text = str(body)

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, resp):
        self.resp = resp
        self.posted = []

    def post(self, url, json, timeout):
        self.posted.append(json)
        return self.resp


def err(reason, message="x"):
    return {"error": {"message": message, "errors": [{"reason": reason}]}}


@pytest.mark.parametrize(
    "code,body,kind",
    [
        (403, err("dailyLimitExceeded"), "fatal"),
        (429, err("rateLimitExceeded"), "temporary"),
        (403, err("userRateLimitExceeded"), "temporary"),
        (400, err("invalidArgument", "Invalid To header"), "recipient"),
        (401, err("authError"), "fatal"),
        (503, {}, "temporary"),
    ],
)
def test_gmail_errors(code, body, kind):
    t = GmailApiTransport(FakeSession(FakeResp(code, body)))
    with pytest.raises(SendError) as e:
        t.send(msg())
    assert e.value.kind == kind


def test_gmail_ok_sends_raw():
    s = FakeSession(FakeResp(200, {"id": "18c"}))
    m = msg()
    assert GmailApiTransport(s).send(m) == m["Message-ID"]
    assert "raw" in s.posted[0]
