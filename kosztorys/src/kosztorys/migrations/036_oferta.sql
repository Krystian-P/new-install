-- Czego nie ma w kontrakcie Oferta. Obie tabele zna tylko ekran oferty.

-- Dla firmy: co widzi klient oraz ceny i ilości zakupu przy każdym wierszu.
CREATE TABLE offer_extras (
    investment_id bigint NOT NULL REFERENCES investments ON DELETE CASCADE,
    offer_id text NOT NULL,
    detail text NOT NULL,
    purchases jsonb NOT NULL DEFAULT '{}',
    PRIMARY KEY (investment_id, offer_id)
);

-- Wydane oferty razem z danymi firmy i klienta z dnia wydania.
-- Wierszy się nie zmienia, więc nie rusza ich też „Cofnij”.
CREATE TABLE issued_offers (
    investment_id bigint NOT NULL REFERENCES investments,
    offer_id text NOT NULL,
    data jsonb NOT NULL,
    PRIMARY KEY (investment_id, offer_id)
);
