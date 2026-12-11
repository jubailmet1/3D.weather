"""فحص قصير لمصدر الغبار GEFS-Aerosols على AWS (دون حساب): هل الملفات موجودة؟ ومنذ متى؟ وما قيم الغبار في السعودية؟"""
import re
import sys
import traceback
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

BUCKET = "https://noaa-gefs-pds.s3.amazonaws.com"
POINTS = {"الرياض": (24.71, 46.72), "الجبيل": (27.0, 49.66), "جدة": (21.54, 39.17),
          "القصيم": (26.30, 43.77), "الكويت": (29.23, 47.97), "الدمام": (26.47, 49.80)}
OUT = []


def say(*a):
    line = " ".join(str(x) for x in a)
    OUT.append(line)
    print(line, flush=True)


def listing(prefix, delimiter=None, limit=200):
    params = {"list-type": "2", "prefix": prefix, "max-keys": str(limit)}
    if delimiter:
        params["delimiter"] = delimiter
    r = requests.get(BUCKET + "/", params=params, timeout=60)
    r.raise_for_status()
    ns = {"s": "http://s3.amazonaws.com/doc/2006-03-01/"}
    root = ET.fromstring(r.content)
    keys = [e.text for e in root.findall("s:Contents/s:Key", ns)]
    dirs = [e.text for e in root.findall("s:CommonPrefixes/s:Prefix", ns)]
    return keys, dirs


def idx_lines(key):
    r = requests.get(f"{BUCKET}/{key}.idx", timeout=60)
    if r.status_code != 200:
        return None
    rows = []
    for line in r.text.strip().splitlines():
        p = line.split(":")
        rows.append((int(p[1]), p[3], p[4], p[5] if len(p) > 5 else "", line))
    return rows


def fetch_ranges(key, rows, want):
    data = b""
    for i, (off, var, lev, fc, _) in enumerate(rows):
        if want(var, lev):
            end = rows[i + 1][0] - 1 if i + 1 < len(rows) else ""
            r = requests.get(f"{BUCKET}/{key}", headers={"Range": f"bytes={off}-{end}"}, timeout=120)
            r.raise_for_status()
            data += r.content
    return data


def read_points(blob):
    import eccodes as ec
    Path("probe.grib2").write_bytes(blob)
    out = []
    with open("probe.grib2", "rb") as f:
        while (g := ec.codes_grib_new_from_file(f)) is not None:
            name = ec.codes_get(g, "shortName")
            try:
                label = ec.codes_get(g, "name")
            except Exception:
                label = ""
            vals = {}
            for city, (lat, lon) in POINTS.items():
                vals[city] = round(ec.codes_grib_find_nearest(g, lat, lon)[0].value, 4)
            out.append((name, label, vals))
            ec.codes_release(g)
    return out


def probe_date(d, hour="00", step="f012"):
    ymd = d.strftime("%Y%m%d")
    base = f"gefs.{ymd}/{hour}/chem/"
    keys, dirs = listing(base, delimiter="/")
    if not dirs and not keys:
        say(f"{ymd}: لا يوجد مجلد chem")
        return None
    say(f"{ymd}: مجلدات chem = {dirs}")
    for sub in dirs:
        ks, _ = listing(sub, limit=400)
        short = [k.split('/')[-1] for k in ks if not k.endswith('.idx')]
        say(f"   {sub} -> {len(short)} ملفا، أمثلة: {short[:4]}")
    sub = next((x for x in dirs if "pgrb2ap25" in x), None)
    if not sub:
        return None
    ks, _ = listing(sub, limit=600)
    pick = [k for k in ks if step in k and not k.endswith(".idx")]
    say(f"   ملفات {step}: {[k.split('/')[-1] for k in pick][:6]}")
    if not pick:
        return None
    key = pick[0]
    rows = idx_lines(key)
    if rows is None:
        say(f"   لا يوجد فهرس .idx لـ {key}")
        return None
    say(f"   الملف {key} فيه {len(rows)} رسالة. المتغيرات (أول 40):")
    for r in rows[:40]:
        say("     ", r[4])
    dusty = lambda var, lev: bool(re.search(r"DUST|PM10|AOT|AOD", var, re.I))
    blob = fetch_ranges(key, rows, dusty)
    say(f"   حجم بيانات الغبار المنزلة: {len(blob)} بايت")
    if blob:
        for name, label, vals in read_points(blob):
            say(f"   {name} | {label} | {vals}")
    return True


def main():
    today = datetime.now(timezone.utc).date()
    dates = [today - timedelta(days=2), datetime(2025, 12, 9).date(), datetime(2025, 5, 4).date(),
             datetime(2025, 1, 6).date(), datetime(2024, 5, 5).date(), datetime(2023, 5, 5).date(),
             datetime(2022, 5, 5).date(), datetime(2021, 5, 5).date(), datetime(2020, 12, 1).date()]
    for d in dates:
        say(f"===== {d} =====")
        try:
            probe_date(d)
        except Exception as e:
            say("   خطأ:", repr(e))
            say(traceback.format_exc()[-600:])
    Path("data").mkdir(exist_ok=True)
    Path("data/probe_dust.txt").write_text("\n".join(OUT), encoding="utf-8")


if __name__ == "__main__":
    main()
    sys.exit(0)
