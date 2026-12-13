import pytest

from sheets_mailer.sheet import GoogleSheet, _col_letter


class Resp:
    def __init__(self, code):
        self.status_code = code


class ApiError(Exception):
    def __init__(self, code):
        super().__init__(f"HTTP {code}")
        self.response = Resp(code)


class FakeWorksheet:
    """То, что gspread.Worksheet делает с ячейками, без сети."""

    def __init__(self, values, fail_first=0):
        self.values = [list(r) for r in values]
        self.calls = []
        self.fail_first = fail_first

    def _maybe_fail(self):
        if self.fail_first:
            self.fail_first -= 1
            raise ApiError(429)

    def get_all_values(self):
        self._maybe_fail()
        return [list(r) for r in self.values]

    def row_values(self, n):
        return list(self.values[n - 1])

    def col_values(self, n):
        return [r[n - 1] if len(r) >= n else "" for r in self.values]

    def append_row(self, row):
        self.values.append(list(row))

    def batch_update(self, data):
        self._maybe_fail()
        self.calls.append(data)
        for item in data:
            ref = item["range"]
            letters = "".join(c for c in ref if c.isalpha())
            row = int("".join(c for c in ref if c.isdigit()))
            col = 0
            for ch in letters:
                col = col * 26 + ord(ch) - 64
            while len(self.values) < row:
                self.values.append([])
            line = self.values[row - 1]
            line += [""] * (col - len(line))
            line[col - 1] = item["values"][0][0]


def test_col_letter():
    assert [_col_letter(i) for i in (1, 26, 27, 52)] == ["A", "Z", "AA", "AZ"]


def test_read_ensure_update():
    ws = FakeWorksheet([["Email", "Имя"], ["a@x.example", "Анна"], ["", ""], ["b@x.example"]])
    gs = GoogleSheet(ws, FakeWorksheet([["Email"], ["@spam.example"]]))
    rows = gs.read_rows()
    assert [(r.number, r.get("Email")) for r in rows] == [(2, "a@x.example"), (4, "b@x.example")]
    assert rows[1].get("Имя") == ""

    gs.ensure_columns(["Статус", "Отправлено"])
    assert ws.values[0] == ["Email", "Имя", "Статус", "Отправлено"]
    gs.ensure_columns(["Статус"])  # второй раз шапку не трогает
    assert len(ws.calls) == 1

    gs.update_row(4, {"Статус": "отправлено", "Отправлено": "2026-12-14 10:00"})
    assert ws.calls[-1] == [
        {"range": "C4", "values": [["отправлено"]]},
        {"range": "D4", "values": [["2026-12-14 10:00"]]},
    ]
    assert gs.read_blacklist() == ["@spam.example"]


def test_retries_on_quota():
    sleeps = []
    ws = FakeWorksheet([["Email"], ["a@x.example"]], fail_first=2)
    gs = GoogleSheet(ws, None, sleep=sleeps.append)
    assert len(gs.read_rows()) == 1
    assert sleeps == [2.0, 4.0]


def test_gives_up_on_permission_error():
    ws = FakeWorksheet([["Email"]])

    def denied():
        raise ApiError(403)

    ws.get_all_values = denied
    with pytest.raises(ApiError):
        GoogleSheet(ws, None, sleep=lambda s: None).read_rows()
