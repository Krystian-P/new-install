# Kosztorys

Aplikacja, która z projektu instalacji w PDF tworzy kosztorys materiałowy.

## Ustawienia

| Zmienna | Znaczenie |
| --- | --- |
| `DATABASE_URL` | Adres serwera Postgres. Baza z tego adresu nie jest zmieniana. |
| `KOSZTORYS_DB` | Nazwa osobnej bazy kosztorysu, domyślnie `kosztorys`. Aplikacja zakłada ją przy starcie. |
| `ADMIN_LOGIN`, `ADMIN_PASSWORD` | Pierwsze konto, zakładane tylko wtedy, gdy nie ma jeszcze żadnego. Hasło ma co najmniej 12 znaków. |
| `KOSZTORYS_DANE` | `przyklad` pokazuje zmyślone dane przykładowe zamiast bazy. Zmiany znikają po ponownym uruchomieniu, a pliki są wyłączone. Tylko do pracy lokalnej. |
| `COOKIE_SECURE` | `0` tylko przy pracy lokalnej bez HTTPS. |
| `R2_ENDPOINT` | Adres magazynu plików Cloudflare R2. Dla zasobnika w UE: `https://<id konta>.eu.r2.cloudflarestorage.com`, bez nazwy zasobnika. |
| `R2_BUCKET` | Nazwa prywatnego zasobnika na wgrane PDF-y. |
| `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` | Klucz z prawem odczytu i zapisu tylko do tego zasobnika. |

Bez żadnego z ustawień `R2_*` aplikacja działa, ale nie przyjmuje plików. Gdy podasz tylko część, nie wystartuje.

Hasła, klucze i adres bazy wpisuje się w ustawieniach usługi, nigdy w repo.

## Jak to jest zbudowane

| Plik | Zawartość |
| --- | --- |
| `contracts.py` | Kontrakty danych, wspólne dla ekranów i silnika |
| `repository.py` | Jeden interfejs odczytu, zapisu i cofania. Wersje: `sample.py` i `database.py` |
| `screens.py`, `ui.py` | Wykrywanie ekranów i wszystko, czego ekran potrzebuje |
| `templates/ui.html`, `static/` | Wspólne klocki, styl i skrypt |
| `ekrany/` | Ekrany, każdy w swoim folderze. [Jak dodać ekran](src/kosztorys/ekrany/README.md) |

Migracja bazy ma w nazwie numer zadania, na przykład `036_oferta.sql`.

## Praca lokalna

    pip install -e '.[dev]'
    uvicorn kosztorys.web:app --reload

Konta są w bazie, więc Postgres jest potrzebny także przy danych przykładowych.

Testy potrzebują serwera Postgres, na którym wolno zakładać bazy:

    TEST_DATABASE_URL=postgresql://localhost/postgres pytest

## Cenniki producentów

    kosztorys-cennik purmo
    kosztorys-cennik uponor katalog.pdf --zapisz

Bez pliku program pobiera aktualny cennik ze strony producenta. Bez `--zapisz` tylko pokazuje, co odczytał. Zapis trafia do bazy z `DATABASE_URL` i `KOSZTORYS_DB`. Ponowne wczytanie nie dubluje produktów i nie zmienia wpisanych rabatów, a ceny z nowszego cennika zapisuje obok starych.

Cenników ani odczytanych cen nie wolno dodawać do repo.
