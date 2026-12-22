"""يبني site/index.html: تضاريس GFS ثلاثية الأبعاد مع درجات الضباب."""
import json
from pathlib import Path
import math, re, time
from datetime import datetime
import requests
import eccodes as ec
from plotly.offline import get_plotlyjs
from download import CITIES, URL, latest_cycle, fetch, variables
from fog_score import score_fog
from visibility import visibility_km, AQ
from gefs_dust import dust_for, LATS, LONS
from airports import AIRPORTS


def terrain():
    c = latest_cycle()
    params = {"dir": f"/gfs.{c:%Y%m%d}/{c:%H}/atmos",
              "file": f"gfs.t{c:%H}z.pgrb2.0p25.f000", "subregion": "",
              "leftlon": 32, "rightlon": 62, "toplat": 35, "bottomlat": 10,
              "var_HGT": "on", "var_LAND": "on", "lev_surface": "on"}
    r = requests.get(URL, params=params, timeout=120)
    r.raise_for_status()
    Path("terrain.grib2").write_bytes(r.content)
    grids = {}
    with open("terrain.grib2", "rb") as f:
        while (g := ec.codes_grib_new_from_file(f)) is not None:
            grids[ec.codes_get(g, "shortName")] = {
                (round(float(a), 2), round(float(o), 2)): float(v)
                for a, o, v in zip(ec.codes_get_array(g, "latitudes"),
                                   ec.codes_get_array(g, "longitudes"),
                                   ec.codes_get_array(g, "values"))}
            ec.codes_release(g)
    height = grids["orog"]
    land = grids["lsm"]
    lats = sorted({k[0] for k in height})
    lons = sorted({k[1] for k in height})
    z = [[round(max(height[a, o], 0) * 3.28084) for o in lons] for a in lats]
    color = [[z[i][j] if land[a, o] >= 0.5 else -1500
              for j, o in enumerate(lons)] for i, a in enumerate(lats)]
    return {"x": lons, "y": lats, "z": z, "color": color}


LEVELS = {925: 2500, 850: 5000, 700: 10000, 500: 18000, 300: 30000, 200: 39000}


def levels(results):
    """رطوبة ورياح كل مستوى ضغط لكل مدينة، من نفس دورة النتائج."""
    times = sorted({r["valid_utc"] for r in results})
    cycle = datetime.fromisoformat(times[0])
    out = {}
    for valid in times:
        hour = int((datetime.fromisoformat(valid) - cycle).total_seconds() // 3600)
        fetch(cycle, hour)
        raw = {}
        with open("gfs.grib2", "rb") as f:
            while (g := ec.codes_grib_new_from_file(f)) is not None:
                key = (ec.codes_get(g, "shortName"), ec.codes_get(g, "level"))
                for city, (lat, lon, _) in CITIES.items():
                    raw[(city, *key)] = ec.codes_grib_find_nearest(g, lat, lon)[0].value
                ec.codes_release(g)
        out[valid] = {city: [{"mb": mb, "ft": ft, "rh": round(raw[city, "r", mb]),
                              "kt": round(math.hypot(raw[city, "u", mb], raw[city, "v", mb]) * 1.94384)}
                             for mb, ft in LEVELS.items()] for city in CITIES}
    return out


BORDERS = ("https://raw.githubusercontent.com/nvkelso/natural-earth-vector/"
           "master/geojson/ne_50m_admin_0_boundary_lines_land.geojson")


def borders():
    """حدود الدول من Natural Earth (ملكية عامة)، مقصوصة على المنطقة."""
    r = requests.get(BORDERS, timeout=120)
    r.raise_for_status()
    x, y = [], []
    for feature in r.json()["features"]:
        g = feature["geometry"]
        lines = [g["coordinates"]] if g["type"] == "LineString" else g["coordinates"]
        for line in lines:
            for k, (lon, lat) in enumerate(line):
                # نقاط إضافية كل 0.2 درجة تقريبا كي يتبع الخط بروز التضاريس ولا يختفي تحت الجبال
                a, b = line[k - 1] if k else (lon, lat)
                n = max(1, math.ceil(max(abs(lon - a), abs(lat - b)) / 0.2))
                for s in range(1, n + 1):
                    o, l = a + (lon - a) * s / n, b + (lat - b) * s / n
                    inside = 32 <= o <= 62 and 10 <= l <= 35
                    x.append(round(o, 2) if inside else None)
                    y.append(round(l, 2) if inside else None)
            x.append(None)
            y.append(None)
    return {"x": x, "y": y}


def fields():
    """يقرأ gfs.grib2: كل متغير كقاموس (عرض, طول) -> قيمة."""
    out = {}
    with open("gfs.grib2", "rb") as f:
        while (g := ec.codes_grib_new_from_file(f)) is not None:
            other = ec.codes_get(g, "typeOfLevel") == "isobaricInhPa" and ec.codes_get(g, "level") != 925
            if ec.codes_get(g, "stepType") == "instant" and not other:
                key = (ec.codes_get(g, "shortName"), ec.codes_get(g, "typeOfLevel"))
                out[key] = {(round(float(a), 2), round(float(o), 2)): float(v)
                            for a, o, v in zip(ec.codes_get_array(g, "latitudes"),
                                               ec.codes_get_array(g, "longitudes"),
                                               ec.codes_get_array(g, "values"))}
            ec.codes_release(g)
    return out


def pack(field, lats, lons, unit):
    """شبكة قيم كنص مضغوط: محرف لكل نقطة (القيمة / unit، من 0 إلى 110). يفكه draw() في الصفحة."""
    out = []
    for a in lats:
        for o in lons:
            v = min(110, max(0, int((field.get((a, o)) or 0) / unit + 1e-6)))
            out.append(chr(48 + v if v < 79 else 82 + v))
    return "".join(out)


def rh_levels():
    """الرطوبة النسبية لكل مستوى ضغط من gfs.grib2 على شبكة 0.5 درجة (لرسم الغيوم المحتملة)."""
    out = {}
    with open("gfs.grib2", "rb") as f:
        while (g := ec.codes_grib_new_from_file(f)) is not None:
            if ec.codes_get(g, "shortName") == "r" and ec.codes_get(g, "typeOfLevel") == "isobaricInhPa":
                out[ec.codes_get(g, "level")] = {
                    (round(float(a), 2), round(float(o), 2)): float(v)
                    for a, o, v in zip(ec.codes_get_array(g, "latitudes"),
                                       ec.codes_get_array(g, "longitudes"),
                                       ec.codes_get_array(g, "values"))}
            ec.codes_release(g)
    return out


def dust_pm(budget=420):
    """PM10 وPM2.5 من CAMS لشبكة 1 درجة، بدفعات 40 موقعا وبمعدل يحترم حد Open-Meteo.
    إن تجاوز الجلب مهلته الكلية (بالثواني) أو فشل أحد الطلبات ثلاثا يُلغى الغبار ويكمل المشروع."""
    start = time.monotonic()
    pts = [(float(a), float(o)) for a in range(10, 36) for o in range(32, 63)]
    out = {}
    for i in range(0, len(pts), 40):
        chunk = pts[i:i + 40]
        for attempt in range(3):
            if time.monotonic() - start > budget:
                raise RuntimeError("انتهت مهلة جلب الغبار")
            try:
                r = requests.get(AQ, params={
                    "latitude": ",".join(str(a) for a, _ in chunk),
                    "longitude": ",".join(str(o) for _, o in chunk),
                    "hourly": "pm10,pm2_5", "domains": "cams_global",
                    "timezone": "UTC", "past_days": 1, "forecast_days": 5}, timeout=40)
                r.raise_for_status()
                break
            except requests.RequestException as e:
                print("إعادة محاولة:", e.__class__.__name__)
                time.sleep(30)
        else:
            raise RuntimeError("تعذر جلب CAMS")
        data = r.json()
        for (a, o), loc in zip(chunk, data if isinstance(data, list) else [data]):
            h = loc["hourly"]
            out[a, o] = dict(zip(h["time"], zip(h["pm10"], h["pm2_5"])))
        time.sleep(6)  # نحو 400 موقع في الدقيقة، دون حد 600
    return out


def storm_fields():
    """يقرأ من gfs.grib2 المطر المتراكم (tp) وCAPE وCIN والماء القابل للهطول (pwat)."""
    out = {}
    with open("gfs.grib2", "rb") as f:
        while (g := ec.codes_grib_new_from_file(f)) is not None:
            name = ec.codes_get(g, "shortName")
            if name == "cape" and ec.codes_get(g, "typeOfLevel") != "surface":
                name = "mucape"  # CAPE لأكثر طرد هوائي عدم استقرارا في أدنى 255 مب
            if ec.codes_get(g, "typeOfLevel") == "isobaricInhPa" and ec.codes_get(g, "level") == 700 and name in ("r", "w"):
                name = "rh700" if name == "r" else "w700"  # رطوبة وحركة رأسية عند 700 hPa للرعد الديناميكي
            if name in ("tp", "cape", "mucape", "cin", "pwat", "rh700", "w700"):
                out[name, str(ec.codes_get(g, "stepRange")) if name == "tp" else ""] = {
                    (round(float(a), 2), round(float(o), 2)): float(v)
                    for a, o, v in zip(ec.codes_get_array(g, "latitudes"),
                                       ec.codes_get_array(g, "longitudes"),
                                       ec.codes_get_array(g, "values"))}
            ec.codes_release(g)
    return out


def rain_3h(sf, prev=None):
    """مطر آخر 3 ساعات بالمليمتر. GFS يعطي 3 ساعات عند f003 وf009...، و6 ساعات عند f006 وf012...؛
    في الحالة الثانية نطرح مطر أول 3 ساعات (من الملف السابق prev)."""
    for (name, sr), field in sf.items():
        k = re.fullmatch(r"(\d+)-(\d+)", sr)
        if name == "tp" and k and int(k[2]) - int(k[1]) == 3:
            return field
    for (name, sr), field in sf.items():
        k = re.fullmatch(r"(\d+)-(\d+)", sr)
        if name == "tp" and k and int(k[2]) - int(k[1]) == 6:
            first = (prev or {}).get(("tp", f"{k[1]}-{int(k[1]) + 3}"))
            if first:
                return {p: max(0.0, v - first.get(p, 0)) for p, v in field.items()}
    return None


def gate_thunder(ts, *rain):
    """لا رعد بلا مطر في النموذج: إن خلت الساعات الثلاث قبل الوقت وبعده من المطر يُخفض المؤشر تحت أدنى عتبة.
    على الأحداث الماضية خفّض هذا الإنذارات الكاذبة من 187 إلى 75، والإصابات من 34 إلى 26 من 61."""
    known = [r for r in rain if r is not None]
    return min(ts, 15) if known and max(known) < 0.05 else ts


def thunder_index(cape, cin, pwat, mucape=None, rh700=None, w700=None, dyn_scale=1.0):
    """مؤشر رعد 0-100 هو الأكبر من مركبتين:
    1) حمل حراري: CAPE مخفضا بالكبح CIN ومقيدا بالرطوبة المتاحة وبرطوبة 700 hPa (يكشف رعد الساحل والصيف).
    2) ديناميكي: رطوبة 700 hPa × حركة صاعدة عندها (يكشف رعد المنخفضات العلوية في الشمال حيث CAPE صفر).
    mucape يُهمل عمدا: اختبرناه فزاد الإنذارات الكاذبة 4 أضعاف دون كشف الرعد الشمالي.
    المركبة الثانية مضبوطة على 15 يوم-محطة ضمن عينة صغيرة، فتُعامل كإشارة أولية لا كمعايرة نهائية."""
    conv = 100 * min(1, max(0, cape) / 2000) * (1 - min(1, abs(cin) / 200)) * min(1, max(0, pwat) / 25)
    if rh700 is None or w700 is None:
        return conv
    conv *= min(1, max(0, (rh700 - 30) / 20))  # حمل حراري بلا رطوبة في منتصف الجو إنذار كاذب غالبا (جازان)
    dyn = dyn_scale * 100 * min(1, max(0, (rh700 - 40) / 40)) * min(1, max(0, -w700 / 0.4))
    return max(conv, dyn)


def grid(results, ground):
    """حقول الظواهر لكل وقت كشبكات مضغوطة، وملف storm.json لقيم المطارات."""
    sea, high, mtn = set(), set(), set()
    for i, lat in enumerate(ground["y"]):
        for j, lon in enumerate(ground["x"]):
            if ground["color"][i][j] == -1500:
                sea.add((lat, lon))
            if ground["z"][i][j] > 2000:  # بالقدم: 925mb قريب من الأرض
                high.add((lat, lon))
            if ground["z"][i][j] > 6500:  # نحو 2000م: 700hPa قريب من الأرض هناك والحركة الرأسية تأثرها التضاريس
                mtn.add((lat, lon))
    times = sorted({r["valid_utc"] for r in results})
    cycle = datetime.fromisoformat(times[0])
    out = {}
    storm_log, dpm = {}, None
    rains, prev = [], None
    for valid in times:  # جولة أولى للمطر: يحتاج كل وقت إلى الملف السابق، ويحتاج الرعد إلى مطر الوقت التالي
        fetch(cycle, int((datetime.fromisoformat(valid) - cycle).total_seconds() // 3600))
        sf = storm_fields()
        rains.append(rain_3h(sf, prev))
        prev = sf
    lats5, lons5 = ground["y"][::2], ground["x"][::2]
    cams_tried = False
    for step, valid in enumerate(times):
        when = datetime.fromisoformat(valid)
        fetch(cycle, int((when - cycle).total_seconds() // 3600))
        data = fields()
        rad_field, adv_field = {}, {}
        for lat in ground["y"]:
            for lon in ground["x"]:
                p = {k: v[lat, lon] for k, v in data.items()}
                values = variables(p, None, when)
                # رياح البحر: هل توجد نقطة بحرية على بعد 25-100 كم عكس الريح؟
                u, v = p["10u", "heightAboveGround"], p["10v", "heightAboveGround"]
                speed = math.hypot(u, v) or 1
                values["onshore"] = int(any(
                    (round((lat - v / speed * d) * 4) / 4,
                     round((lon - u / speed * d) * 4) / 4) in sea
                    for d in (0.25, 0.5, 1.0)))
                if (lat, lon) in high:
                    values["inversion"] = None
                fog = score_fog(values)
                rad, adv = fog["إشعاعي"]["score"], fog["انجرافي"]["score"]
                if (lat, lon) in sea:  # الضباب الإشعاعي لا يتكون فوق البحر
                    rad = 0
                rad_field[lat, lon], adv_field[lat, lon] = rad, adv
        sf = storm_fields()
        rain, cape, cin, pwat = rains[step], sf.get(("cape", "")), sf.get(("cin", "")), sf.get(("pwat", ""))
        rh700, w700 = sf.get(("rh700", "")), sf.get(("w700", ""))
        after = rains[step + 1] if step + 1 < len(times) else None
        rain_field, thunder_field = {}, {}
        for lat in ground["y"]:
            for lon in ground["x"]:
                if rain:
                    rain_field[lat, lon] = rain.get((lat, lon), 0)
                if cape and cin and pwat:
                    raw = thunder_index(cape[lat, lon], cin[lat, lon], pwat[lat, lon], None,
                                        rh700[lat, lon] if rh700 else None, w700[lat, lon] if w700 else None,
                                        0.5 if (lat, lon) in mtn else 1.0)
                    thunder_field[lat, lon] = gate_thunder(raw, rain and rain.get((lat, lon), 0),
                                                           after and after.get((lat, lon), 0))
        storm_log[valid] = {}
        for city, (_, clat, clon) in AIRPORTS.items():  # قيم المطر والرعد عند المطارات للتسجيل والتحقق لاحقا
            k = (min(ground["y"], key=lambda a: abs(a - clat)), min(ground["x"], key=lambda o: abs(o - clon)))
            storm_log[valid][city] = {"rain": rain_field.get(k), "ts": thunder_field.get(k), "v": 2}
        try:  # غبار GEFS-Aerosols: PM10 غبار سطحي µg/m3، ويظهر على الخريطة بدل تقدير CAMS إن توفر
            gd, gcyc, glead = dust_for(when)
        except Exception as e:
            print("تعذر غبار GEFS:", e.__class__.__name__, e)
            gd = None
        if gd:
            for city, (_, clat, clon) in AIRPORTS.items():
                k = (min(LATS, key=lambda a: abs(a - clat)), min(LONS, key=lambda o: abs(o - clon)))
                storm_log[valid][city]["dust"] = round(gd.get(k, 0), 1)
        elif not cams_tried:  # CAMS احتياط بطيء: لا نجلبه إلا إن تعذر GEFS
            cams_tried, dpm = True, dust_pm_safe()
        dust_field = {}
        for lat in range(10, 36):
            for lon in range(32, 63):
                pm = (dpm or {}).get((float(lat), float(lon)), {}).get(when.strftime("%Y-%m-%dT%H:00"))
                if not pm or None in pm:
                    continue
                p = {k: v[float(lat), float(lon)] for k, v in data.items()}
                vals = variables(p, None, when)
                vis = visibility_km(vals["temp"], vals["rh"], vals["wind"] * 1.94384, vals["dir"],
                                    (when.hour + 3) % 24, pm[1], pm[0], 10, 5, 60, 2,
                                    2000 if (float(lat), float(lon)) in sea else 40000, 1.0)
                # مؤشر الغبار: انخفاض الرؤية مضروبا في حصة الجسيمات الخشنة
                dust_field[float(lat), float(lon)] = max(0, 100 * (1 - vis / 10)) * min(1, max(0, pm[0] - pm[1]) / 20)
        y, x = ground["y"], ground["x"]
        out[valid] = {"rad": pack(rad_field, y, x, 1), "adv": pack(adv_field, y, x, 1)}
        if rain_field:
            out[valid]["rain"] = pack(rain_field, y, x, 0.5)
        if thunder_field:
            out[valid]["thunder"] = pack(thunder_field, y, x, 1)
        if gd:
            out[valid]["dust"], out[valid]["src"] = pack(gd, LATS, LONS, 10), "GEFS"
        elif dust_field:
            out[valid]["cams"] = pack(dust_field, [float(a) for a in range(10, 36)], [float(o) for o in range(32, 63)], 1)
        rh = rh_levels()
        out[valid]["rh"] = {mb: pack(rh[mb], lats5, lons5, 1) for mb in LEVELS if mb in rh}
        out[valid]["ap"] = {c: [d.get("rain"), d.get("ts"), d.get("dust")] for c, d in storm_log[valid].items()}
        print(valid, "مطر:", "نعم" if rain else "لا", "| غبار:", "GEFS" if gd else "CAMS" if dust_field else "لا",
              "| رعد>=20:", sum(v >= 20 for v in thunder_field.values()))
    Path("storm.json").write_text(json.dumps(storm_log, ensure_ascii=False), encoding="utf-8")
    return out


PAGE = Path(__file__).with_name("page.html").read_text(encoding="utf-8")


def dust_pm_safe():
    try:
        return dust_pm()
    except Exception as e:
        print("تعذر بيانات الغبار:", e)
        return None


def main():
    results = json.loads(Path("results.json").read_text(encoding="utf-8"))
    html = PAGE
    ground = terrain()
    for key, data in (("__TERRAIN__", ground), ("__GRID__", grid(results, ground)), ("__RESULTS__", results),
                      ("__CITIES__", CITIES), ("__AIRPORTS__", {c: [a, o] for c, (_, a, o) in AIRPORTS.items()}), ("__LEVELS__", levels(results)), ("__BORDERS__", borders())):
        html = html.replace(key, json.dumps(data, ensure_ascii=False))
    html = html.replace("__PLOTLY__", get_plotlyjs())
    Path("site").mkdir(exist_ok=True)
    Path("site/index.html").write_text(html, encoding="utf-8")
    print("تم إنشاء site/index.html")


if __name__ == "__main__":
    main()
