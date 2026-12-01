"""A synthetic Western network and synthetic public files for `chatlmp_markets.network.west`: four 230 kV stations in two
balancing areas in a line, with a parallel 115 kV path. No real file, and nothing derived from OpenStreetMap; the CAISO
files of the local enrichment are synthetic stand-ins too."""
from __future__ import annotations

import json
import sys
import types
import zipfile
from html import escape
from pathlib import Path

import pandas as pd
import shapely
import shapely.geometry
from pyproj import Transformer
from shapely.geometry import LineString, box, shape

from chatlmp.osm_region.region import Extract

from chatlmp_markets.network.west import Sources, west_config

POLY = box(-121.0, 36.0, -118.0, 38.0)
STATIONS = {  # name: (lon, lat, voltages, operator, OSM id)
    "Alpha": (-120.0, 37.0, "230000", "Pacific Gas and Electric Company", 101),
    "Bravo": (-119.6, 37.0, "230000;115000", "Pacific Gas and Electric Company", 102),
    "Charlie": (-119.2, 37.0, "230000;115000", "NV Energy", 103),
    "Delta": (-118.8, 37.0, "230000;115000", "NV Energy", 104),
    "Echo": (-119.6, 37.2, "115000", "", 105),
    "Foxtrot": (-119.0, 37.2, "115000", "", 106),
}
LINES = [("Alpha", "Bravo", "230000"), ("Bravo", "Charlie", "230000"), ("Charlie", "Delta", "230000"), ("Bravo", "Echo", "115000"),
         ("Charlie", "Foxtrot", "115000"), ("Foxtrot", "Delta", "115000")]


def extract_frames() -> Extract:
    cfg = west_config(polygon=POLY)
    to_m = Transformer.from_crs(4326, cfg.crs, always_xy=True)

    def hx(g):
        return shapely.to_wkb(shapely.transform(g, lambda c: __import__("numpy").column_stack(to_m.transform(c[:, 0], c[:, 1])))).hex()

    s_rows, l_rows = [], []
    for name, (lon, lat, volts, op, osm) in STATIONS.items():
        s_rows.append({"osm_id": osm, "name": f"{name} Substation", "voltage": volts, "substation": "transmission", "operator": op or None, "ref": None,
                       "frequency": "60", "wkb": hx(box(lon - 0.002, lat - 0.002, lon + 0.002, lat + 0.002))})
    for i, (a, b, v) in enumerate(LINES):
        (ax, ay), (bx, by) = STATIONS[a][:2], STATIONS[b][:2]
        l_rows.append({"osm_id": 201 + i, "type": "line", "line": None, "voltage": v, "frequency": "60", "circuits": "1", "cables": "3", "wires": "single",
                       "operator": STATIONS[a][3] or None, "name": f"{a} - {b}", "ref": None, "location": "overhead", "wkb": hx(LineString([(ax, ay), (bx, by)]))})
    plants = [{"osm_id": 301, "name": "Alpha Plant", "source": "gas", "output": "600 MW", "output_mw": "600", "operator": None,
               "wkb": hx(shapely.Point(-120.0005, 37.0))},
              {"osm_id": 302, "name": "Delta Plant", "source": "gas", "output": "400 MW", "output_mw": "400", "operator": None,
               "wkb": hx(shapely.Point(-118.8005, 37.0))}]
    return Extract(lines=pd.DataFrame(l_rows), substations=pd.DataFrame(s_rows), plants=pd.DataFrame(plants),
                   generators=pd.DataFrame(columns=["osm_id", "name", "source", "output", "output_mw", "operator", "wkb"]))


def write_xlsx(path: Path, rows: list[list]) -> Path:
    """A minimal .xlsx: inline strings, one sheet, what `evidence.read_xlsx` reads."""
    def cell(r: int, c: int, v) -> str:
        if v is None or v == "":
            return ""
        col = ""
        n = c + 1
        while n:
            n, m = divmod(n - 1, 26)
            col = chr(65 + m) + col
        return f'<c r="{col}{r}" t="inlineStr"><is><t>{escape(str(v))}</t></is></c>'

    body = "".join(f'<row r="{i + 1}">{"".join(cell(i + 1, j, v) for j, v in enumerate(row))}</row>' for i, row in enumerate(rows))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Target="worksheets/sheet1.xml" Type="x"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", f'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{body}</sheetData></worksheet>')
    return path


PLANT_HEAD = ["Utility ID", "Utility Name", "Plant Code", "Plant Name", "State", "Latitude", "Longitude", "Balancing Authority Code",
              "Grid Voltage (kV)", "Grid Voltage 2 (kV)", "Grid Voltage 3 (kV)"]


def write_sources(root: Path) -> Sources:
    root.mkdir(parents=True, exist_ok=True)
    write_xlsx(root / "plant.xlsx", [["title"], PLANT_HEAD,
                                     [1, "U", 1, "Alpha Plant", "CA", 37.0, -120.0005, "CISO", "230", "", ""],
                                     [2, "U", 2, "Delta Plant", "NV", 37.0, -118.8005, "NEVP", "230", "", ""],
                                     [3, "U", 3, "Pseudo Tied", "NV", 37.0, -118.8006, "CISO", "230", "", ""]])  # outside CISO's extent? no: see the test
    write_xlsx(root / "sales.xlsx", [["group"], ["blank"], ["Utility Number", "Utility Name", "State", "BA Code"],
                                     [1, "Pacific Gas & Electric Co", "CA", "CISO"], [2, "Nevada Power Co", "NV", "NEVP"]])
    (root / "eia930.csv").write_text(
        '"Balancing Authority","Data Date","Hour Number","Directly Interconnected Balancing Authority","Interchange (MW)","Local Time at End of Hour","UTC Time at End of Hour","Region","DIBA_Region"\n'
        'CISO,07/01/2026,1,NEVP,120,x,x,CAL,SW\nNEVP,07/01/2026,1,CISO,-110,x,x,SW,CAL\n'
        'CISO,07/01/2026,2,NEVP,300,x,x,CAL,SW\nNEVP,07/01/2026,2,CISO,-290,x,x,SW,CAL\n'
        'CISO,07/01/2026,1,AZPS,50,x,x,CAL,SW\nAZPS,07/01/2026,1,CISO,-50,x,x,SW,CAL\n')
    (root / "counties.zip").write_bytes(b"")  # read only by `network.footprints`, which the tests replace (`FakeFootprints`)
    write_eia_zips(root)
    return Sources(gpkg="unused", eia860=str(root / "plant.xlsx"), eia861=str(root / "f861.zip"), eia930=[str(root / "eia930.csv")],
                   census_counties=str(root / "counties.zip"))


def write_eia_zips(root: Path) -> None:
    """`write_sources`' workbooks as EIA ships them: the plant schedule inside EIA-860's zip, the sales sheet inside EIA-861's
    beside the customer-sited sheet a reader must not take."""
    with zipfile.ZipFile(root / "eia860.zip", "w") as z:
        z.write(root / "plant.xlsx", "2___Plant_Y2025.xlsx")
        z.writestr("3_1_Generator_Y2025.xlsx", b"not read")
    decoy = write_xlsx(root / "cs.xlsx", [["g"], ["b"], ["Utility Number", "Utility Name", "State", "BA Code"], [9, "Decoy Co", "CA", "BANC"]])
    with zipfile.ZipFile(root / "f861.zip", "w") as z:
        z.write(decoy, "Sales_Ult_Cust_CS_2025.xlsx")
        z.write(root / "sales.xlsx", "Sales_Ult_Cust_2025.xlsx")


def write_enrichment(root: Path) -> dict[str, str]:
    """Synthetic stand-ins for the CAISO files a user may add locally (`build.load_enrich`)."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "nomogram.csv").write_text('NOMOGRAM_ID\n"99750_ALPHA  _230_99797_BRAVO_230_BR_1 _1"\n')
    (root / "nodes.csv").write_text("NODE\nALPHA_2_UNIT\nPOD_BRAVO_6_SOLAR-APND\nNEVP_CHARLIE_NEVP-APND\nSRP_SRP.SCL-APND\n")
    return {"caiso_constraints": str(root / "nomogram.csv"), "caiso_nodes": str(root / "nodes.csv")}


CISO_FOOTPRINT = box(-121.0, 36.0, -119.45, 38.0)


class FakeFootprints(types.ModuleType):
    """Stands in for `chatlmp_markets.network.footprints` (`build`, `read_geojson`, `write_geojson`): `build` returns
    `polys` and records its calls; the GeoJSON pair round-trips through a plain FeatureCollection."""

    def __init__(self, polys: dict | None = None):
        super().__init__("chatlmp_markets.network.footprints")
        self.polys = dict(polys if polys is not None else {"CISO": CISO_FOOTPRINT})
        self.calls: list[tuple] = []

    def build(self, eia861_zip, gazetteer_zip, areas):
        self.calls.append((str(eia861_zip), str(gazetteer_zip), tuple(areas)))
        return {a: g for a, g in self.polys.items() if a in set(areas)}

    @staticmethod
    def write_geojson(polys, path) -> None:
        feats = [{"type": "Feature", "properties": {"area": a}, "geometry": shapely.geometry.mapping(g)} for a, g in polys.items()]
        Path(path).write_text(json.dumps({"type": "FeatureCollection", "features": feats}))

    @staticmethod
    def read_geojson(path) -> dict:
        d = json.loads(Path(path).read_text())
        return {f["properties"]["area"]: shape(f["geometry"]) for f in d["features"]}


def install_footprints(monkeypatch, polys: dict | None = None) -> FakeFootprints:
    fake = FakeFootprints(polys)
    monkeypatch.setitem(sys.modules, "chatlmp_markets.network.footprints", fake)
    return fake
