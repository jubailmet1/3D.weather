"""غبار GEFS-Aerosols (NOAA) من AWS بلا حساب: تركيز الغبار السطحي PM10 بوحدة µg/m3.
الملف عالمي بدقة 0.25 درجة؛ نقرأ رسالة الغبار وحدها بنطاق بايتات من الفهرس (idx)."""
import time
from pathlib import Path
from datetime import datetime, timedelta, timezone
import numpy as np
import requests
import eccodes as ec

BASE = "https://noaa-gefs-pds.s3.amazonaws.com"
LATS = [10 + 0.5 * i for i in range(51)]   # 10..35
LONS = [32 + 0.5 * i for i in range(61)]   # 32..62
_cache = {}


def _get(url, **kw):
    for attempt in range(3):
        try:
            r = requests.get(url, timeout=60, **kw)
            if r.status_code in (200, 206, 404):
                return r
        except requests.RequestException:
            pass
        time.sleep(3 * (attempt + 1))
    return None


def cycles(now=None):
    """أحدث دورات GEFS (كل 6 ساعات) من الأحدث إلى الأقدم، آخر 36 ساعة."""
    now = (now or datetime.now(timezone.utc)) - timedelta(hours=5)  # الدورة تتأخر بضع ساعات
    base = now.replace(minute=0, second=0, microsecond=0, hour=now.hour - now.hour % 6)
    return [base - timedelta(hours=6 * i) for i in range(6)]


def parse_dust(blob):
    """من بايتات رسالة GRIB واحدة إلى {(lat,lon): µg/m3} على شبكة 0.5 درجة."""
    Path("dust_gefs.grib2").write_bytes(blob)
    with open("dust_gefs.grib2", "rb") as f:
        g = ec.codes_grib_new_from_file(f)
        lat = ec.codes_get_array(g, "latitudes")
        lon = ec.codes_get_array(g, "longitudes")
        val = ec.codes_get_array(g, "values")
        ec.codes_release(g)
    lon = np.where(lon > 180, lon - 360, lon)
    keep = (lat >= 10) & (lat <= 35) & (lon >= 32) & (lon <= 62) \
        & (np.abs(lat * 2 - np.round(lat * 2)) < 1e-6) & (np.abs(lon * 2 - np.round(lon * 2)) < 1e-6)
    return {(round(float(a) * 2) / 2, round(float(o) * 2) / 2): float(v) for a, o, v in zip(lat[keep], lon[keep], val[keep])
            if v == v and v < 1e8}


def one(cycle, lead):
    """حقل الغبار لدورة ومهلة معينتين، أو None إن لم يتوفر."""
    k = (cycle, lead)
    if k in _cache:
        return _cache[k]
    ymd, hh = f"{cycle:%Y%m%d}", f"{cycle:%H}"
    key = f"gefs.{ymd}/{hh}/chem/pgrb2ap25/gefs.chem.t{hh}z.a2d_0p25.f{lead:03d}.grib2"
    out = None
    r = _get(f"{BASE}/{key}.idx")
    if r is not None and r.status_code == 200:
        rows = []
        for line in r.text.strip().splitlines():
            p = line.split(":")
            if len(p) >= 6:
                rows.append((int(p[1]), p[3], line))
        for i, (off, var, line) in enumerate(rows):
            if var == "PMTC" and "aerosol=Dust dry" in line:
                end = rows[i + 1][0] - 1 if i + 1 < len(rows) else ""
                b = _get(f"{BASE}/{key}", headers={"Range": f"bytes={off}-{end}"})
                if b is not None and b.content[:4] == b"GRIB":
                    try:
                        out = parse_dust(b.content)
                    except Exception as e:
                        print("تعذر قراءة الغبار:", e.__class__.__name__, e)
                break
    _cache[k] = out
    return out


def dust_for(valid):
    """غبار GEFS لوقت صلاحية (datetime بتوقيت UTC): أحدث دورة تغطيه، أقرب مهلة 3 ساعات."""
    for cyc in cycles():
        hours = (valid - cyc).total_seconds() / 3600
        if hours < 0 or hours > 240:
            continue
        lead = int(round(hours / 3.0)) * 3
        f = one(cyc, lead)
        if f:
            return f, cyc, lead
    return None, None, None


_pcache = {}
WANT = {"pm10": ("PMTC", "aerosol=Total aerosol"), "pm2_5": ("PMTF", "aerosol=Total aerosol"),
        "dust": ("PMTC", "aerosol=Dust dry")}


def point_values(cycle, lead, pts):
    """PM10 وPM2.5 الكليان وغبار PM10 (µg/m3) عند نقاط {اسم: (lat, lon)} من ملف GEFS واحد، أو None."""
    k = (cycle, lead)
    if k in _pcache:
        return _pcache[k]
    ymd, hh = f"{cycle:%Y%m%d}", f"{cycle:%H}"
    key = f"gefs.{ymd}/{hh}/chem/pgrb2ap25/gefs.chem.t{hh}z.a2d_0p25.f{lead:03d}.grib2"
    out = None
    r = _get(f"{BASE}/{key}.idx")
    if r is not None and r.status_code == 200:
        rows = []
        for line in r.text.strip().splitlines():
            p = line.split(":")
            if len(p) >= 6:
                rows.append((int(p[1]), p[3], line))
        got = {n: {} for n in pts}
        ok = True
        for name, (var, tag) in WANT.items():
            hit = next(((i, off) for i, (off, v, ln) in enumerate(rows) if v == var and tag in ln), None)
            if not hit:
                ok = False
                break
            i, off = hit
            end = rows[i + 1][0] - 1 if i + 1 < len(rows) else ""
            b = _get(f"{BASE}/{key}", headers={"Range": f"bytes={off}-{end}"})
            if b is None or b.content[:4] != b"GRIB":
                ok = False
                break
            Path("pt_gefs.grib2").write_bytes(b.content)
            with open("pt_gefs.grib2", "rb") as f:
                g = ec.codes_grib_new_from_file(f)
                for city, (lat, lon) in pts.items():
                    got[city][name] = ec.codes_grib_find_nearest(g, lat, lon)[0].value
                ec.codes_release(g)
        out = got if ok else None
    _pcache[k] = out
    return out


def city_series(valids, pts):
    """{مدينة: {"YYYY-mm-ddTHH:00": {pm10, pm2_5, dust}}} لأوقات صلاحية (datetime UTC)."""
    series = {c: {} for c in pts}
    for when in valids:
        for cyc in cycles():
            hours = (when - cyc).total_seconds() / 3600
            if hours < 0 or hours > 240:
                continue
            v = point_values(cyc, int(round(hours / 3.0)) * 3, pts)
            if v:
                for c, d in v.items():
                    series[c][when.strftime("%Y-%m-%dT%H:00")] = d
                break
    return series
