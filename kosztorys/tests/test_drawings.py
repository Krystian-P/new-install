import re

import boto3
import pytest
from moto.server import ThreadedMotoServer
from test_web import LOGIN, SERVER, client, settings  # noqa: F401

from kosztorys import drawings

pytestmark = pytest.mark.skipif(not SERVER, reason="brak TEST_DATABASE_URL")
PDF = b"%PDF-1.7\n" + b"rysunek" * 100_000


@pytest.fixture
def bucket(settings, monkeypatch):  # noqa: F811
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0)
    server.start()
    host, port = server.get_host_and_port()
    values = {
        "R2_ENDPOINT": f"http://{host}:{port}",
        "R2_BUCKET": "projekty",
        "R2_ACCESS_KEY_ID": "test",
        "R2_SECRET_ACCESS_KEY": "test",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    s3 = boto3.resource(
        "s3",
        endpoint_url=values["R2_ENDPOINT"],
        aws_access_key_id="test",
        aws_secret_access_key="test",
        region_name="us-east-1",
    )
    result = s3.create_bucket(Bucket="projekty")
    result.objects.all().delete()
    yield result
    server.stop()


def log_in(c):
    c.post("/logowanie", data=LOGIN)


def new_investment(c):
    log_in(c)
    c.post("/inwestycje", data={"name": "Dom"})
    return re.search(r'href="(/inwestycje/\d+)"', c.get("/").text)[1]


def upload(c, page, content=PDF, name="Rzut parteru – ąę.pdf"):
    return c.post(f"{page}/pliki", files={"file": (name, content, "application/pdf")})


def file_link(text):
    return re.search(r'href="(/pliki/\d+)"', text)[1]


def test_uploaded_file_survives_restart(bucket):
    with client() as c:
        page = new_investment(c)
        r = upload(c, page)
        assert r.status_code == 200 and "Rzut parteru – ąę.pdf" in r.text
    with client() as c:
        log_in(c)
        r = c.get(file_link(c.get(page).text))
        assert r.content == PDF
        assert r.headers["content-disposition"].startswith("attachment")
        assert "%C4%85%C4%99.pdf" in r.headers["content-disposition"]


def test_files_require_login(bucket):
    with client() as c:
        page = new_investment(c)
        link = file_link(upload(c, page).text)
        c.cookies.clear()
        for r in (
            c.get(page, follow_redirects=False),
            c.get(link, follow_redirects=False),
            c.post(f"{page}/pliki", files={"file": ("a.pdf", PDF)}, follow_redirects=False),
        ):
            assert (r.status_code, r.headers["location"]) == (303, "/logowanie")


def test_rejects_wrong_files(bucket, monkeypatch):
    with client() as c:
        page = new_investment(c)
        r = upload(c, page, b"PK zwykly zip")
        assert r.status_code == 400 and "nie jest plik PDF" in r.text
        assert c.post(f"{page}/pliki", files={"inne": ("a.pdf", PDF)}).status_code == 400
        assert upload(c, "/inwestycje/999999").status_code == 404
        monkeypatch.setattr(drawings, "MAX_BYTES", 1000)
        assert upload(c, page).status_code == 413
        r = upload(c, page, PDF[:2000])
        assert r.status_code == 400 and "za duży" in r.text
        assert list(bucket.objects.all()) == []


def test_same_file_is_stored_once(bucket):
    with client() as c:
        page = new_investment(c)
        upload(c, page)
        r = upload(c, page, name="kopia.pdf")
        assert r.status_code == 400 and "już w tej inwestycji" in r.text
        assert len(list(bucket.objects.all())) == 1


def test_storage_failure_is_reported(bucket):
    with client() as c:
        page = new_investment(c)
        link = file_link(upload(c, page).text)
        bucket.objects.all().delete()
        assert c.get(link).status_code == 502
        bucket.delete()
        r = upload(c, page, PDF + b"2")
        assert r.status_code == 502 and "Nie udało się zapisać" in r.text
        assert r.text.count('href="/pliki/') == 1


def test_works_without_storage(settings):  # noqa: F811
    with client() as c:
        page = new_investment(c)
        assert "nie jest jeszcze włączone" in c.get(page).text
        assert upload(c, page).status_code == 503


def test_partial_storage_settings_stop_start(settings, monkeypatch):  # noqa: F811
    monkeypatch.setenv("R2_BUCKET", "projekty")
    with pytest.raises(RuntimeError, match="R2_ENDPOINT"), client():
        pass
