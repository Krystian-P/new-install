-- Ulubione producenci i systemy, wspólne dla całej firmy.
CREATE TABLE katalog_ulubione (
    rodzaj text NOT NULL CHECK (rodzaj IN ('producent', 'system')),
    nazwa text NOT NULL,
    PRIMARY KEY (rodzaj, nazwa)
);
