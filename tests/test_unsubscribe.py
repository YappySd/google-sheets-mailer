import io

from sheets_mailer.unsubscribe import make_app, make_token, read_token, unsubscribe_url


def call(app, method, path, body=b""):
    out = {}

    def start(status, headers):
        out["status"] = status

    env = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "CONTENT_LENGTH": str(len(body)),
        "wsgi.input": io.BytesIO(body),
    }
    page = b"".join(app(env, start)).decode()
    return out["status"], page


def test_token_roundtrip_and_tamper():
    token = make_token("Ivan@Shop.example", "secret")
    assert read_token(token, "secret") == "ivan@shop.example"
    assert read_token(token, "other") is None
    head, sig = token.split(".")
    forged = make_token("victim@shop.example", "guess").split(".")[0] + "." + sig
    assert read_token(forged, "secret") is None
    assert read_token("мусор", "secret") is None


def test_url():
    assert unsubscribe_url("https://u.example/", "a@b.example", "s").startswith("https://u.example/u/")


def test_get_shows_button_and_does_not_unsubscribe():
    done = []
    app = make_app("s", done.append, "Магазин")
    status, page = call(app, "GET", "/u/" + make_token("a@b.example", "s"))
    assert status.startswith("200") and "<form" in page and "a@b.example" in page
    assert done == []


def test_post_unsubscribes_one_click():
    done = []
    app = make_app("s", done.append)
    status, _ = call(app, "POST", "/u/" + make_token("a@b.example", "s"), b"List-Unsubscribe=One-Click")
    assert status.startswith("200") and done == ["a@b.example"]


def test_bad_token_and_unknown_path():
    app = make_app("s", lambda e: None)
    assert call(app, "POST", "/u/abc.def")[0].startswith("400")
    assert call(app, "GET", "/")[0].startswith("404")
    assert call(app, "GET", "/health")[0].startswith("200")
