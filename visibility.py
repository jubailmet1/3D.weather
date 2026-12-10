"""طريقة محطة مطار الجبيل (تقدير الرؤية من الانطفاء الضوئي ثم تصنيف الظاهرة)
مطبقة على كل المدن، بتوقعات GFS لكل ثلاث ساعات وجسيمات CAMS."""
import json, math
from datetime import datetime, timedelta, timezone
from pathlib import Path
import requests
from download import CITIES

AQ = "https://air-quality-api.open-meteo.com/v1/air-quality"
# (المسافة للبحر بالأمتار، معامل الصناعة). المسافة محسوبة من موقع مطار المرصد على خط الساحل
# (الدمام OEDF 22.9كم، الجبيل 10.4كم، الدوحة 0.8كم، جدة 7كم، الأحساء 81كم). وللمدينة الساحلية
# البعيد مرصدها تُقرّب: الدمام وجدة بمسافة مركز المدينة، والجبيل 5كم (قيمة محطتك).
# معامل الصناعة 1.2 للمدن الصناعية فقط (لرياح 270°-90° كما في الجبيل).
CFG = {"الجبيل": (5000, 1.2), "الدمام": (2000, 1.2), "الدوحة": (800, 1.0),
       "جدة": (2500, 1.0), "الأحساء": (81000, 1.0)}
GEFS = "https://nomads.ncep.noaa.gov/cgi-bin/filter_gefs_chem_0p25.pl"
KSA = timezone(timedelta(hours=3))


def dew_point(t, rh):
    a, b = 17.27, 237.7
    alpha = a * t / (b + t) + math.log(max(rh, 1) / 100)
    return b * alpha / (a - alpha)


def visibility_km(t, rh, wind_kn, wdir, hour, pm25, pm10, no2, so2, o3, nh3, sea_m, industrial, p=1013.25):
    """نسخة مطابقة لدالة calculateVisibility في مشروع الجبيل."""
    mps = wind_kn * 0.51444
    f_rh = math.inf if rh >= 100 else (1 - rh / 100) ** -0.6
    sig = (pm25 * 3.0 * f_rh + (pm10 - pm25) * 0.6
           + no2 * 0.40 + so2 * 0.30 + nh3 * 0.20
           + o3 * 0.10 * (1.5 if 10 <= hour <= 16 else 1.0)
           + rh * mps * math.exp(-sea_m / 5000) * 0.05
           + max(0, (pm10 - pm25) - 20) * 0.8
           + 11.4 * (p / 1013.25) * (288.15 / (t + 273.15)))
    if wind_kn > 20 and rh < 60:
        wind_c = 1 + mps * 0.08
    elif wind_kn > 15 and rh < 70:
        wind_c = 1 + mps * 0.05
    elif wind_kn > 10:
        wind_c = 1 + mps * 0.015
    else:
        wind_c = 1 / (1 + 0.02 * mps)
    sig *= (industrial if (wdir >= 270 or wdir <= 90) else 1.0) * wind_c * (1.3 if (t < 20 and hour < 10) else 1.0)
    return max(0.1, min(50, 3.912 / (sig / 1000))) if sig != math.inf else 0.1


def wmo(vis, rh, t, pm25, pm10, wind_kn):
    """نسخة مطابقة لدالة getWMOCode في مشروع الجبيل."""
    spread = t - dew_point(t, rh)
    coarse = max(0, pm10 - pm25)
    if vis >= 10:
        return "SKC", "صحو"
    if vis <= 1 and rh >= 85 and spread <= 3:
        return "FG", "ضباب"
    if coarse >= 30 and wind_kn >= 15 and rh < 75:
        if vis < 2:
            return "BLDU", "غبار مثار كثيف"
        if vis < 5:
            return "BLDU", "غبار مثار"
    if coarse >= 20 and pm10 >= 80 and rh < 75:
        return ("DU", "غبار") if vis < 5 else ("DU", "غبار خفيف")
    if 1 < vis <= 5 and rh >= 75 and spread <= 5 and coarse < 20:
        return "BR", "ضباب خفيف"
    if pm25 >= 50 and pm25 / max(1, pm10) >= 0.6:
        return "FU", "دخان/عوالق صناعية"
    if 5 < vis < 10 and pm25 >= 20:
        return "HZ", "سديم خفيف"
    if vis <= 5 and pm25 >= 15:
        return "HZ", "سديم"
    return "HZ", "سديم خفيف"


def air_quality(lat, lon):
    r = requests.get(AQ, params={
        "latitude": lat, "longitude": lon, "forecast_days": 5, "past_days": 1,
        "timezone": "UTC", "domains": "cams_global",
        "hourly": "pm10,pm2_5,dust,nitrogen_dioxide,sulphur_dioxide,ozone"}, timeout=60)
    r.raise_for_status()
    h = r.json()["hourly"]
    return {t: {k: h[k][i] for k in h if k != "time"} for i, t in enumerate(h["time"])}


def gefs_series(results):
    """مصدر بديل: GEFS-Aerosols من NOAA بصيغة GRIB2 (تجريبي، لم يُختبر حيا)."""
    import time
    import eccodes as ec
    times = sorted({r["valid_utc"] for r in results})
    cycle = datetime.fromisoformat(times[0])
    out = {c: {} for c in CITIES}
    seen = set()
    for valid in times:
        when = datetime.fromisoformat(valid)
        hour = int((when - cycle).total_seconds() // 3600)
        time.sleep(10)
        r = requests.get(GEFS, params={
            "dir": f"/gefs.{cycle:%Y%m%d}/{cycle:%H}/chem/pgrb2ap25",
            "file": f"gefs.chem.t{cycle:%H}z.a2d_0p25.f{hour:03d}.grib2",
            "all_var": "on", "all_lev": "on", "subregion": "",
            "leftlon": 32, "rightlon": 62, "toplat": 35, "bottomlat": 10}, timeout=120)
        r.raise_for_status()
        if not r.content.startswith(b"GRIB"):
            raise ValueError("ليس GRIB")
        Path("aerosols.grib2").write_bytes(r.content)
        vals = {c: {} for c in CITIES}
        with open("aerosols.grib2", "rb") as f:
            while (g := ec.codes_grib_new_from_file(f)) is not None:
                name = ec.codes_get(g, "shortName")
                seen.add(name)
                for city, (lat, lon, _) in CITIES.items():
                    vals[city][name] = ec.codes_grib_find_nearest(g, lat, lon)[0].value
                ec.codes_release(g)
        for city, v in vals.items():
            if "pmtf" in v and "pmtc" in v:
                out[city][when.strftime("%Y-%m-%dT%H:00")] = {
                    "pm10": v["pmtc"], "pm2_5": v["pmtf"], "dust": None,
                    "nitrogen_dioxide": None, "sulphur_dioxide": None, "ozone": None}
    print("متغيرات GEFS-Aerosols الموجودة:", sorted(seen))
    return out


def build(results):
    out, notes, backup = {}, [], None
    for city, (lat, lon, _) in CITIES.items():
        try:
            aq = air_quality(lat, lon)
        except (requests.RequestException, KeyError, ValueError) as e:
            notes.append(f"{city}: تعذر CAMS ({e.__class__.__name__})")
            try:
                backup = backup or gefs_series(results)
                aq = backup[city]
                notes.append(f"{city}: المصدر البديل GEFS-Aerosols")
            except Exception as e2:  # أي فشل: لا نخمّن، نترك المدينة بلا نتيجة
                notes.append(f"{city}: تعذر البديل ({e2.__class__.__name__})")
                continue
        sea_m, industrial = CFG[city]
        rows = []
        for r in (x for x in results if x["city"] == city):
            v, when = r["values"], datetime.fromisoformat(r["valid_utc"])
            q = aq.get(when.strftime("%Y-%m-%dT%H:00"))
            if not q or None in (q["pm10"], q["pm2_5"]) or v.get("temp") is None or v.get("rh") is None:
                continue
            kn = v["wind"] * 1.94384
            pm10 = q["pm10"]  # يشمل الغبار أصلا؛ لا نضيف dust حتى لا يتكرر
            args = (v["temp"], v["rh"], kn, v["dir"], when.astimezone(KSA).hour, q["pm2_5"], pm10,
                    q["nitrogen_dioxide"] or 10, q["sulphur_dioxide"] or 5, q["ozone"] or 60, 2, sea_m, industrial)
            vis = visibility_km(*args)
            code, ar = wmo(vis, v["rh"], v["temp"], q["pm2_5"], pm10, kn)
            rows.append({"valid": when.isoformat(), "t": when.astimezone(KSA).strftime("%d/%m %H:%M"), "vis": round(vis, 1), "code": code,
                         "ar": ar, "dust": None if q.get("dust") is None else round(q["dust"]), "pm10": round(pm10), "pm25": round(q["pm2_5"]),
                         "rh": round(v["rh"]), "kn": round(kn), "spread": v["spread"]})
        out[city] = rows
    return out, notes


PAGE = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>الرؤية والظاهرة</title>
<style>body{font-family:sans-serif;background:#0f1720;color:#eee;padding:8px}a{color:#8cf}select{width:100%;font-size:16px;margin:8px 0}
table{width:100%;border-collapse:collapse;font-size:12px;text-align:center}td,th{border:1px solid #456;padding:4px}
.FG{background:#7a1f5a}.BR{background:#4d3a73}.BLDU,.DU{background:#7a5a1f}.FU,.HZ{background:#2f3b46}</style></head><body>
<a href="index.html">العودة للخريطة</a><h3>الرؤية المتوقعة والظاهرة (طريقة محطة الجبيل)</h3>
<p style="font-size:13px">تقدير الرؤية من الانطفاء الضوئي (جسيمات CAMS + رطوبة ورياح GFS) ثم تصنيف الظاهرة بعتبات المحطة.
تقدير غير معاير، ولا يستخدم لقرارات السلامة. NOTES</p>
<select id="c"></select><table id="t"></table>
<script>const D=__DATA__,$=id=>document.getElementById(id);
Object.keys(D).forEach(n=>$("c").add(new Option(n,n)));
function draw(){const worst=D[$("c").value].reduce((a,b)=>b.vis<a.vis?b:a,{vis:99});
$("t").innerHTML="<tr><th>الوقت</th><th>الرؤية كم</th><th>الظاهرة</th><th>PM10</th><th>غبار CAMS</th><th>PM2.5</th><th>رطوبة</th><th>رياح kt</th></tr>"+
D[$("c").value].map(r=>"<tr class='"+r.code+"'><td>"+r.t+"</td><td>"+r.vis+"</td><td>"+r.ar+" "+r.code+"</td><td>"+r.pm10+"</td><td>"+(r.dust??"-")+"</td><td>"+r.pm25+"</td><td>"+r.rh+"%</td><td>"+r.kn+"</td></tr>").join("");}
$("c").onchange=draw;draw();</script></body></html>"""


def save_phen(data, results):
    """يحفظ أول توقع بمهلة 12-24 ساعة (رؤية وظاهرة) للمقارنة لاحقا برصد METAR."""
    log_path = Path("data/log.json")
    log = json.loads(log_path.read_text(encoding="utf-8")) if log_path.exists() else {"forecasts": {}, "obs": {}}
    cycle = datetime.fromisoformat(min(r["valid_utc"] for r in results))
    for city, rows in data.items():
        for r in rows:
            lead = (datetime.fromisoformat(r["valid"]) - cycle).total_seconds() / 3600
            if 12 <= lead <= 24:
                log.setdefault("phen", {}).setdefault(f"{city}|{r['valid']}", {
                    k: r[k] for k in ("vis", "code", "pm10", "pm25", "rh", "kn", "spread")})
    log_path.parent.mkdir(exist_ok=True)
    log_path.write_text(json.dumps(log, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")


def main():
    results = json.loads(Path("results.json").read_text(encoding="utf-8"))
    data, notes = build(results)
    save_phen(data, results)
    Path("site/visibility.html").write_text(
        PAGE.replace("__DATA__", json.dumps(data, ensure_ascii=False)).replace("NOTES", " ".join(notes)),
        encoding="utf-8")
    page = Path("site/index.html")
    link = '<p><a style="color:#8cf" href="visibility.html">الرؤية والظاهرة (غبار وضباب)</a></p>'
    page.write_text(page.read_text(encoding="utf-8").replace("</h3>", "</h3>" + link, 1), encoding="utf-8")
    print({c: len(r) for c, r in data.items()}, notes)


if __name__ == "__main__":
    main()
