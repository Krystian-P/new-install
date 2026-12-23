# Kosztorys

Aplikacja, która z projektu instalacji w PDF tworzy kosztorys materiałowy.

## Ustawienia

| Zmienna | Znaczenie |
| --- | --- |
| `DATABASE_URL` | Adres serwera Postgres. Baza z tego adresu nie jest zmieniana. |
| `KOSZTORYS_DB` | Nazwa osobnej bazy kosztorysu, domyślnie `kosztorys`. Aplikacja zakłada ją przy starcie. |
| `ADMIN_LOGIN`, `ADMIN_PASSWORD` | Pierwsze konto, zakładane tylko wtedy, gdy nie ma jeszcze żadnego. Hasło ma co najmniej 12 znaków. |
| `COOKIE_SECURE` | `0` tylko przy pracy lokalnej bez HTTPS. |
| `R2_ENDPOINT` | Adres magazynu plików Cloudflare R2. Dla zasobnika w UE: `https://<id konta>.eu.r2.cloudflarestorage.com`, bez nazwy zasobnika. |
| `R2_BUCKET` | Nazwa prywatnego zasobnika na wgrane PDF-y. |
| `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` | Klucz z prawem odczytu i zapisu tylko do tego zasobnika. |

Bez żadnego z ustawień `R2_*` aplikacja działa, ale nie przyjmuje plików. Gdy podasz tylko część, nie wystartuje.

Hasła, klucze i adres bazy wpisuje się w ustawieniach usługi, nigdy w repo.

## Praca lokalna

    pip install -e '.[dev]'
    uvicorn kosztorys.web:app --reload

Testy potrzebują serwera Postgres, na którym wolno zakładać bazy:

    TEST_DATABASE_URL=postgresql://localhost/postgres pytest
