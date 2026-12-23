"""Rysunki do testów powstają tutaj, bo projekty klientów nie trafiają do repo."""

import pytest

from kosztorys.drawing import METERS_PER_POINT, DrawingError, read_drawing
from kosztorys.floor_heating import RISER, Loop, measure
from kosztorys.heating_materials import Assumptions, concerns, cut_plan, materials

MAGENTA, GREEN = "1 0 1", "0 0.5 0"


class Page:
    def __init__(self, scale=50):
        self.k = METERS_PER_POINT * scale
        self.ops = []

    def line(self, color, *points, dashed=False):
        points = [(x / self.k, y / self.k) for x, y in points]
        self.ops.append(f"{color} RG 0.7 w")
        for a, b in zip(points, points[1:]):
            n = max(1, round(((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5 * self.k / 0.2)) if dashed else 1
            for i in range(n):
                s, e = i / n, (i + (0.7 if dashed and i < n - 1 else 1)) / n
                p = [a[0] + (b[0] - a[0]) * s, a[1] + (b[1] - a[1]) * s, a[0] + (b[0] - a[0]) * e, a[1] + (b[1] - a[1]) * e]
                self.ops.append("{:.3f} {:.3f} m {:.3f} {:.3f} l S".format(*p))

    def text(self, value, x, y):
        raw = value.encode("cp1252").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
        self.ops.append(f"BT /F 8 Tf {x / self.k:.2f} {y / self.k:.2f} Td ({raw.decode('cp1252')}) Tj ET")

    def legend(self):
        self.line(MAGENTA, (0.2, 0.52), (0.9, 0.52))
        self.text("- ZASILENIE C.O.", 1, 0.5)
        self.line(GREEN, (0.2, 0.22), (0.9, 0.22))
        self.text("- POWROT C.O.", 1, 0.2)

    def save(self, path, *others):
        """Zapisuje PDF z tą stroną i kolejnymi."""
        pages = [self, *others]
        bodies = ["\n".join(p.ops).encode("cp1252") for p in pages]
        kids = b" ".join(b"%d 0 R" % (4 + 2 * i) for i in range(len(pages)))
        objects = [
            b"<</Type/Catalog/Pages 2 0 R>>",
            b"<</Type/Pages/Kids[%s]/Count %d>>" % (kids, len(pages)),
            b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>",
        ]
        for i, body in enumerate(bodies):
            objects += [
                b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 1191 842]/Contents %d 0 R/Resources<</Font<</F 3 0 R>>>>>>" % (5 + 2 * i),
                b"<</Length %d>>\nstream\n%s\nendstream" % (len(body), body),
            ]
        out, offsets = b"%PDF-1.4\n", []
        for i, obj in enumerate(objects, 1):
            offsets.append(len(out))
            out += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
        xref = len(out)
        out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
        path.write_bytes(out + b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(objects) + 1, xref))
        return path


def house(path, **options):
    return house_page(**options).save(path)


def house_page(missing_lead=False, undrawn=False, leads_last=False, scale="1:50", area="8,00"):
    """Trzy pętle o tym samym kształcie, z coraz dłuższymi dojściami."""
    page = Page()
    if scale:
        page.text(scale, 18, 1)
    page.legend()
    for n in range(3):
        x, out = 4 + 3 * n, 4 + 0.1 * n
        leads = [
            (MAGENTA, [(out, 2), (out, 2.5), (x, 2.5), (x, 3)], False),
            (GREEN, [(out + 0.05, 1.8), (out + 0.05, 2.45), (x + 0.05, 2.45), (x + 0.05, 3)], True),
        ]
        if missing_lead and n == 2:
            leads = []
        if not leads_last:
            for color, points, dashed in leads:
                page.line(color, *points, dashed=dashed)
        page.line(MAGENTA, (x, 3), (x, 7), (x + 2, 7), (x + 2, 3.5), (x + 1, 3.5))
        page.line(GREEN, (x + 0.05, 3), (x + 1.5, 3.2), (x + 1.5, 6), (x + 1, 6), (x + 1, 3.5), dashed=True)
        if leads_last:
            for color, points, dashed in leads:
                page.line(color, *points, dashed=dashed)
        page.text(f"0{n + 1}", x + 0.8, 5.2)
        page.text(f"{area} m² VA 400", x + 0.3, 5)
    if undrawn:
        page.text("09", 16, 6.2)
        page.text("6,00 m² VA 200", 15.5, 6)
    return page


@pytest.mark.parametrize("leads_last", [False, True])
def test_measures_loops_with_other_scale_and_colors(tmp_path, leads_last):
    result = measure(read_drawing(house(tmp_path / "a.pdf", leads_last=leads_last)))
    assert [l.name for l in result.loops] == ["01", "02", "03"]
    supply_field = 4 + 2 + 3.5 + 1
    return_field = (1.45**2 + 0.2**2) ** 0.5 + 2.8 + 0.5 + 2.5
    for n, loop in enumerate(result.loops):
        lead = 1 + 1.2 + 2 * (3 * n - 0.1 * n)
        assert loop.length == pytest.approx(supply_field + return_field + lead + RISER, abs=0.1)
        assert loop.manifold == 0


def test_estimates_what_is_not_drawn_and_says_so(tmp_path):
    result = measure(read_drawing(house(tmp_path / "a.pdf", missing_lead=True, undrawn=True)))
    loops = {l.name: l for l in result.loops}
    assert loops["03"].lead == pytest.approx(13, abs=2)
    assert loops["09"].coil == pytest.approx(30)
    text = " ".join(result.warnings)
    assert "03: dojście nie jest narysowane" in text
    assert "09: pętla nie jest narysowana" in text


def test_drawing_without_scale_or_lines_is_refused(tmp_path):
    page = Page()
    page.line(MAGENTA, (1, 1), (2, 2))
    with pytest.raises(DrawingError, match="skali"):
        read_drawing(page.save(tmp_path / "a.pdf"))
    with pytest.raises(DrawingError, match="skan"):
        read_drawing(Page().save(tmp_path / "b.pdf"))


def test_other_installation_is_refused(tmp_path):
    page = Page()
    page.text("1:50", 18, 1)
    page.line(MAGENTA, (1, 1), (2, 2))
    with pytest.raises(DrawingError, match="legendzie"):
        measure(read_drawing(page.save(tmp_path / "a.pdf")))


def test_cut_plan_never_splits_a_loop():
    assert cut_plan([90, 80, 25], (100, 200)) == [200]
    assert cut_plan([90, 90, 90], (100, 200)) == [200, 100]
    with pytest.raises(ValueError, match="nie mieści"):
        cut_plan([250], (100, 200))


def loop(name, box, manifold=0, coil=50.0):
    area = (box[2] - box[0] + 0.1) * (box[3] - box[1] + 0.1)
    return Loop(name, area, 0.1, coil, 5.0, box, manifold)


def test_materials_from_two_fields_in_one_room():
    # Dwa stykające się pola 2 x 3 m w jednym pomieszczeniu.
    loops = [loop("1_a", (0.05, 0.05, 1.95, 2.95)), loop("1_b", (2.05, 0.05, 3.95, 2.95), manifold=None)]
    items = {i.name: i for i in materials([loops], Assumptions(screed_thickness=0.05))}
    assert items["Rura do pętli podłogówki"].quantity == pytest.approx(113)
    assert items["Rozdzielacz, 2 wyjść"].quantity == 1
    assert items["Złączka zaciskowa do rury"].quantity == 4
    assert items["Termostat pokojowy"].quantity == 1
    assert items["Taśma brzegowa"].quantity == pytest.approx(14)
    assert items["Profil dylatacyjny"].quantity == pytest.approx(3)
    assert items["Wylewka"].quantity == pytest.approx(12 * 0.05, abs=0.03)


def test_long_loop_is_reported():
    found = concerns([[loop("1", (0, 0, 2, 2), coil=130.5), loop("2", (0, 0, 2, 2))]])
    assert found == ["Pętla 1 ma 137 m, czyli więcej niż 120 m. Rozważ podział."]
