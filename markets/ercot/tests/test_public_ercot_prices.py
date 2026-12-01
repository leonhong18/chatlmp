"""P1's reader and comparison, on invented price files written at test time (never real ERCOT data)."""
from __future__ import annotations

import zipfile

import numpy as np
import pandas as pd
import pytest


def _invented_dam_csv(folder):
    """INVENTED: an NP4-190-CD-shaped DAM settlement point price file (made-up prices), marked SYNTHETIC. The five hub
    names are ERCOT's own, because the reader looks for them; every price and every other point name is invented."""
    (folder / "SYNTHETIC").write_text("Invented values in ERCOT's DAM Settlement Point Prices layout, for tests only. "
                                      "The hub names are ERCOT's (the reader selects them); prices and the other point "
                                      "name are invented.\n")
    rows = [("10/10/2026", "17:00", h, p, "N") for h, p in
            (("HB_HOUSTON", "31.00"), ("HB_NORTH", "28.00"), ("HB_SOUTH", "30.00"), ("HB_WEST", "20.00"),
             ("HB_PAN", "18.00"), ("XX_NOT_A_HUB", "31.50"))]
    rows += [("10/10/2026", "18:00", "HB_NORTH", "40.00", "N"), ("10/10/2026", "17:00", "HB_NORTH", "99.00", "Y")]
    df = pd.DataFrame(rows, columns=["DeliveryDate", "HourEnding", "SettlementPoint", "SettlementPointPrice", "DSTFlag"])
    p = folder / "dam_spp.csv"
    df.to_csv(p, index=False)
    return p


def test_reader_takes_csv_and_zip_and_drops_the_repeated_hour(tmp_path):
    from chatlmp_market_ercot.prices import read_published

    csv = _invented_dam_csv(tmp_path)
    z = tmp_path / "dam_spp.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.write(csv, "invented_dam_spp.csv")  # any csv inside the zip is read, whatever its name
    for src in (csv, z):
        d = read_published(src)
        hour = d[(d.he == 17) & (d.point == "HB_NORTH")]
        assert hour.price.tolist() == [28.0]  # the DST repeat (Y) is not the hour
    with pytest.raises(ValueError):
        bad = tmp_path / "x.csv"
        bad.write_text("a,b\n1,2\n")
        read_published(bad)


def test_unreadable_price_files_are_refused_by_name(tmp_path):
    from chatlmp_market_ercot.prices import read_published

    junk = tmp_path / "junk.zip"
    junk.write_bytes(b"\x80\x81 not a zip")  # INVENTED: a damaged download
    with pytest.raises(ValueError, match="junk.zip"):
        read_published(junk)
    with pytest.raises(FileNotFoundError, match="gone.csv"):
        read_published(tmp_path / "gone.csv")


def test_a_price_file_without_its_hours_is_refused_by_name(tmp_path):
    """Every price needs its hour: a table with no hour column is no price table, and an hour that does not parse
    refuses the file, as the shared verifier refuses one."""
    from chatlmp_market_ercot.prices import read_published

    no_hour = tmp_path / "no_hour.csv"  # INVENTED: the NP4-190-CD columns without HourEnding
    pd.DataFrame({"DeliveryDate": ["10/10/2026"], "SettlementPoint": ["HB_NORTH"],
                  "SettlementPointPrice": ["28.00"]}).to_csv(no_hour, index=False)
    with pytest.raises(ValueError, match="no_hour.csv"):
        read_published(no_hour)
    bad_hour = tmp_path / "bad_hour.csv"  # INVENTED: an hour that is no hour
    pd.DataFrame({"DeliveryDate": ["10/10/2026"], "HourEnding": ["late"], "SettlementPoint": ["HB_NORTH"],
                  "SettlementPointPrice": ["28.00"], "DSTFlag": ["N"]}).to_csv(bad_hour, index=False)
    with pytest.raises(ValueError, match="bad_hour.csv"):
        read_published(bad_hour)


def test_p1_counts_distinct_hours_never_rows(tmp_path):
    """The same hour twice (two files, or a repeated row) is one hour compared; an hour the files lack is none."""
    from chatlmp_market_ercot import prices as PR

    csv = _invented_dam_csv(tmp_path)
    pub = PR.read_published([csv, csv])  # INVENTED: the same report given twice
    lon = np.array([-95.37, -97.04, -98.2, -102.0, -101.5])
    lat = np.array([29.76, 32.90, 27.8, 31.5, 35.0])
    kv, lmp = np.full(5, 345.0), np.array([29.0, 27.0, 28.5, 22.0, 30.0])
    out = PR.p1(lmp, kv, lon, lat, pub, "2026-10-10", 17)
    assert out["hours_compared"] == 1 and out["hours_in_files"] == 2  # HE17 and HE18, each once
    assert PR.p1(lmp, kv, lon, lat, pub, "2026-10-11", 17)["hours_compared"] == 0


def test_p1_compares_hubs_and_spread_signs(tmp_path):
    from chatlmp_market_ercot import prices as PR

    pub = PR.read_published(_invented_dam_csv(tmp_path))
    # INVENTED buses: one 345 kV bus at the centre of each hub region, prices following the published ones but lower
    pts = {"HB_HOUSTON": (-95.37, 29.76), "HB_NORTH": (-97.04, 32.90), "HB_SOUTH": (-98.2, 27.8),
           "HB_WEST": (-102.0, 31.5), "HB_PAN": (-101.5, 35.0)}
    lon = np.array([p[0] for p in pts.values()] + [-97.0])
    lat = np.array([p[1] for p in pts.values()] + [31.0])
    kv = np.array([345.0] * 5 + [138.0])
    lmp = np.array([29.0, 27.0, 28.5, 22.0, 30.0, 500.0])  # the 138 kV bus never counts
    out = PR.p1(lmp, kv, lon, lat, pub, "2026-10-10", 17)
    assert set(out["hubs"]) == set(PR.HUBS) and out["hubs"]["HB_NORTH"] == {"model": 27.0, "published": 28.0, "buses": 1}
    assert out["spread_sign_agreement"] == {"HB_HOUSTON": True, "HB_SOUTH": True, "HB_WEST": True, "HB_PAN": False}
    assert out["spread_sign_share"] == 0.75 and -1.0 <= out["correlation"] <= 1.0
    # the terms are cited by their item, never quoted at length
    assert "Terms of Use (item 5)" in out["source"] and '"' not in out["source"]
