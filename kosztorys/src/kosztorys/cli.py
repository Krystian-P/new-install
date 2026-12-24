"""Materiały na ogrzewanie podłogowe z rysunków PDF: `kosztorys-ogrzewanie rzut.pdf ...`"""

import argparse

from kosztorys.drawing import read_drawing
from kosztorys.floor_heating import measure
from kosztorys.heating_materials import concerns, materials


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("drawings", nargs="+", metavar="PDF")
    parser.add_argument("--scale", type=int, help="skala, gdy nie ma jej na rysunku, np. 100")
    args = parser.parse_args()
    results = [measure(read_drawing(path, args.scale)) for path in args.drawings]
    drawings = [r.loops for r in results]
    for item in materials(drawings):
        print(f"{item.name:32}{item.quantity:10.1f} {item.unit:5}{item.basis:11}{item.how}")
    print()
    for warning in [w for r in results for w in r.warnings] + concerns(drawings):
        print("-", warning)
