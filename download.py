"""ينزل GFS بصيغة GRIB2 ويحسب درجة الضباب لمدن مختارة خلال 48 ساعة."""
import json, math, time
from pathlib import Path
from datetime import datetime, timedelta, timezone
import requests
import eccodes as ec
from fog_score import score_fog

URL = "https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl"
# الاسم: (العرض, الطول, قطاع اتجاه الرياح القادمة من البحر) - تقريبي
CITIES = {"الدمام": (26.43, 50.10, (0, 135)), "الجبيل": (27.01, 49.66, (0, 120)),
          "الأحساء": (25.38, 49.59, None), "الدوحة": (25.29, 51.53, (330, 120)),
          "جدة": (21.54, 39.17, (200, 340))}


def fetch(cycle, hour):
    cache = Path(f"cache/{cycle:%Y%m%d%H}_{hour:03d}.grib2")
    if cache.exists():
        Path("gfs.grib2").write_bytes(cache.read_bytes())
        return
    time.sleep(10)  # لتجنب حظر الخادم
    params = {"dir": f"/gfs.{cycle:%Y%m%d}/{cycle:%H}/atmos",
              "file": f"gfs.t{cycle:%H}z.pgrb2.0p25.f{hour:03d}",
              "subregion": "", "leftlon": 32, "rightlon": 62,
              "toplat": 35, "bottomlat": 10}
    for v in ("TMP", "DPT", "RH", "UGRD", "VGRD", "LCDC", "APCP", "CAPE", "CIN", "PWAT"):
        params["var_" + v] = "on"
    for lev in ("2_m_above_ground", "10_m_above_ground", "surface",
                "925_mb", "low_cloud_layer", "255-0_mb_above_ground",
                "850_mb", "700_mb", "500_mb", "300_mb", "200_mb",
                "entire_atmosphere_(considered_as_a_single_layer)"):
        params["lev_" + lev] = "on"
    r = requests.get(URL, params=params, timeout=120)
    r.raise_for_status()
    if not r.content.startswith(b"GRIB"):
        raise ValueError("الملف المستلم ليس GRIB")
    with open("gfs.grib2", "wb") as f:
        f.write(r.content)
    cache.parent.mkdir(exist_ok=True)
    cache.write_bytes(r.content)


def read_points():
    out = {c: {} for c in CITIES}
    with open("gfs.grib2", "rb") as f:
        while (g := ec.codes_grib_new_from_file(f)) is not None:
            name = ec.codes_get(g, "shortName")
            level = ec.codes_get(g, "typeOfLevel")
            other = ec.codes_get(g, "typeOfLevel") == "isobaricInhPa" and ec.codes_get(g, "level") != 925
            if ec.codes_get(g, "stepType") == "instant" and not other:
                for city, (lat, lon, _) in CITIES.items():
                    near = ec.codes_grib_find_nearest(g, lat, lon)[0]
                    out[city][(name, level)] = near.value
            ec.codes_release(g)
    return out


def variables(p, sector, valid):
    t = p[("2t", "heightAboveGround")] - 273.15
    td = p[("2d", "heightAboveGround")] - 273.15
    u = p[("10u", "heightAboveGround")]
    v = p[("10v", "heightAboveGround")]
    wind = math.hypot(u, v)
    direction = math.degrees(math.atan2(-u, -v)) % 360
    onshore = 0
    if sector:
        a, b = sector
        onshore = int(a <= direction <= b if a < b else direction >= a or direction <= b)
    local = (valid + timedelta(hours=3)).hour  # توقيت السعودية
    return {"is_night": int(local >= 18 or local <= 6),
            "spread": round(t - td, 1), "wind": round(wind, 1),
            "temp": round(t, 1), "dir": round(direction),
            "low_cloud": p.get(("lcc", "lowCloudLayer")),
            "inversion": round(p[("t", "isobaricInhPa")] - 273.15 - t, 1),
            "onshore": onshore,
            "td_minus_surface": round(td - (p[("t", "surface")] - 273.15), 1),
            "rh": p.get(("2r", "heightAboveGround"))}


def latest_cycle():
    t = datetime.now(timezone.utc) - timedelta(hours=5)
    t = t.replace(hour=t.hour // 6 * 6, minute=0, second=0, microsecond=0)
    for back in range(4):
        cycle = t - timedelta(hours=6 * back)
        try:
            fetch(cycle, 48)
            return cycle
        except (requests.RequestException, ValueError) as e:
            print("دورة غير متاحة:", cycle, e)
            time.sleep(10)
    raise SystemExit("تعذر تنزيل البيانات")


def main():
    cycle = latest_cycle()
    results = []
    for hour in range(0, 49, 3):
        fetch(cycle, hour)
        valid = cycle + timedelta(hours=hour)
        for city, p in read_points().items():
            data = variables(p, CITIES[city][2], valid)
            scores = score_fog(data)
            scores.pop("جبلي")  # يحتاج بيانات تضاريس، يضاف لاحقا
            results.append({"city": city, "valid_utc": valid.isoformat(),
                            "values": data, "fog": scores})
            print(f"{valid:%d/%m %H}Z {city}:",
                  " | ".join(f"{k} {s['score']}" for k, s in scores.items()))
    with open("results.json", "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
