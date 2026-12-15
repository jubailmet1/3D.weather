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
            for lon, lat in line:
                inside = 32 <= lon <= 62 and 10 <= lat <= 35
                x.append(round(lon, 2) if inside else None)
                y.append(round(lat, 2) if inside else None)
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


def clip(poly, t):
    """يقص مضلعا من نقاط (طول, عرض, درجة) ويبقي الجزء الذي درجته >= t."""
    out = []
    for p, q in zip(poly, poly[1:] + poly[:1]):
        if p[2] >= t:
            out.append(p)
        if (p[2] >= t) != (q[2] >= t):
            k = (t - p[2]) / (q[2] - p[2])
            out.append((p[0] + k * (q[0] - p[0]), p[1] + k * (q[1] - p[1]), t))
    return out


def shapes(field, lats, lons, t):
    """مناطق كنتورية (مضلعات محدبة) للدرجات من t فأعلى."""
    polys = []
    for a0, a1 in zip(lats, lats[1:]):
        run = None  # دمج الخلايا الممتلئة المتجاورة لتصغير الملف
        for o0, o1 in zip(lons, lons[1:] + [None]):
            c = [] if o1 is None else [(o, a, field.get((a, o), 0)) for o, a in
                 ((o0, a0), (o1, a0), (o1, a1), (o0, a1))]
            if c and all(v >= t for *_, v in c):
                run = [run[0] if run else o0, o1]
                continue
            if run:
                polys.append([run[0], a0, run[1], a0, run[1], a1, run[0], a1])
                run = None
            if c and any(v >= t for *_, v in c):
                for tri in ([c[0], c[1], c[2]], [c[0], c[2], c[3]]):
                    part = clip(tri, t)
                    if len(part) > 2:
                        polys.append([round(n, 2) for p in part for n in p[:2]])
    return polys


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


def rain_3h(sf):
    """مطر آخر 3 ساعات بالمليمتر: نبحث عن مدى خطوة طوله 3 ساعات تماما، وإلا لا نخمّن."""
    for (name, sr), field in sf.items():
        m = re.fullmatch(r"(\d+)-(\d+)", sr)
        if name == "tp" and m and int(m.group(2)) - int(m.group(1)) == 3:
            return field
    return None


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


def grid(results, ground, dpm=None):
    """درجة الضباب الإشعاعي والانجرافي كمناطق كنتورية (50 و65 و80)."""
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
    storm_log = {}
    for valid in times:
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
        rain, cape, cin, pwat = rain_3h(sf), sf.get(("cape", "")), sf.get(("cin", "")), sf.get(("pwat", ""))
        rh700, w700 = sf.get(("rh700", "")), sf.get(("w700", ""))
        rain_field, thunder_field = {}, {}
        for lat in ground["y"]:
            for lon in ground["x"]:
                if rain:
                    rain_field[lat, lon] = rain.get((lat, lon), 0)
                if cape and cin and pwat:
                    thunder_field[lat, lon] = thunder_index(cape[lat, lon], cin[lat, lon], pwat[lat, lon], None,
                                                            rh700[lat, lon] if rh700 else None,
                                                            w700[lat, lon] if w700 else None,
                                                            0.5 if (lat, lon) in mtn else 1.0)
        storm_log[valid] = {}
        for city, (_, clat, clon) in AIRPORTS.items():  # قيم المطر والرعد عند المطارات للتسجيل والتحقق لاحقا
            k = (min(ground["y"], key=lambda a: abs(a - clat)), min(ground["x"], key=lambda o: abs(o - clon)))
            storm_log[valid][city] = {"rain": rain_field.get(k), "ts": thunder_field.get(k)}
        try:  # غبار GEFS-Aerosols: PM10 غبار سطحي µg/m3، ويظهر على الخريطة بدل تقدير CAMS إن توفر
            gd, gcyc, glead = dust_for(when)
        except Exception as e:
            print("تعذر غبار GEFS:", e.__class__.__name__, e)
            gd = None
        if gd:
            for city, (_, clat, clon) in AIRPORTS.items():
                k = (min(LATS, key=lambda a: abs(a - clat)), min(LONS, key=lambda o: abs(o - clon)))
                storm_log[valid][city]["dust"] = round(gd.get(k, 0), 1)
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
        out[valid] = {k: [shapes(f, ground["y"], ground["x"], t) for t in (50, 65, 80)]
                      for k, f in (("rad", rad_field), ("adv", adv_field))}
        if rain_field:
            out[valid]["rain"] = [shapes(rain_field, ground["y"], ground["x"], t) for t in (2, 10, 25)]
        if thunder_field:
            out[valid]["thunder"] = [shapes(thunder_field, ground["y"], ground["x"], t) for t in (20, 40, 60)]
        if dust_field:
            la, lo = [float(a) for a in range(10, 36)], [float(o) for o in range(32, 63)]
            out[valid]["dust"] = [shapes(dust_field, la, lo, t) for t in (50, 65, 80)]
        if gd:
            out[valid]["dust_gefs"] = [shapes(gd, list(LATS), list(LONS), t) for t in (100, 200, 400)]
        print(valid, "مضلعات:", sum(len(b) for v in out[valid].values() for b in v))
    Path("storm.json").write_text(json.dumps(storm_log, ensure_ascii=False), encoding="utf-8")
    return out


PAGE = """<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>خريطة الضباب 3D</title>
<script>__PLOTLY__</script>
<style>body{margin:0;padding:10px;font-family:sans-serif;background:#0f1720;color:#eee}
#map,#section{height:max(62vh,480px);direction:ltr}
@media (min-width:820px){#map,#section{height:max(88vh,680px)}body{padding:6px 14px}h3{margin:6px 0}}
#zoom{display:flex;justify-content:center;gap:10px;margin:4px}
#zoom button{width:40px;height:34px;font-size:20px;border:0;border-radius:6px;background:#dde;color:#111}
input,select{width:100%;margin:6px 0;font-size:16px}
table{width:100%;border-collapse:collapse;text-align:center;font-size:13px}td,th{border:1px solid #456;padding:5px}
.bar{display:flex;flex-wrap:wrap;justify-content:center;gap:12px;margin:6px}.bar button{padding:8px;border-radius:6px;border:0}
.bar input{width:auto}</style>
</head><body>
<h3>خريطة الضباب 3D (تجريبية)</h3>
<div id="err" style="color:#ff8080"></div>
<script>window.onerror=m=>{document.getElementById("err").textContent="خطأ: "+m}</script>
<div id="time"></div><input id="slider" type="range" min="0" value="0">
<div style="position:relative"><div id="map"></div><div id="section" style="display:none"></div>
</div>
<div class="bar"><button id="all" onclick="setView(0)">المملكة والخليج</button> <button id="east" onclick="setView(1)">الساحل الشرقي</button> <button id="side" onclick="side()">عرض جانبي</button></div>
<div class="bar"><label><input type="checkbox" class="band" value="925,850" checked> منخفضة</label>
<label><input type="checkbox" class="band" value="700,500" checked> متوسطة</label>
<label><input type="checkbox" class="band" value="300,200" checked> عالية</label>
<label><input type="checkbox" id="air" checked> طبقات الجو</label></div>
<select id="kind"><option value="fog">الظاهرة: ضباب</option><option value="dust">الظاهرة: غبار</option><option value="rain">الظاهرة: أمطار غزيرة</option><option value="thunder">الظاهرة: عواصف رعدية</option></select>
<div id="fognote" style="text-align:center;font-size:13px"></div>
<div id="zoom"><button onclick="zoom(0.8)">+</button><button onclick="zoom(1.25)">−</button><button onclick="zoom(0)">⟲</button></div>
<div style="font-size:13px;text-align:center"><span style="color:#18c6ff">■</span> رطب/غيوم محتملة · <span style="color:#c98a3d">●</span> جاف · <span style="color:#bbb">●</span> متوسط · <span style="color:#ff4d4d">◆</span> تيار نفاث · <span style="color:#ffa500">✚</span> رياح قوية<br>دائرة المدينة على الأرض: درجة الضباب</div>
<select id="city"></select><div id="levels"></div><div id="info"></div>
<p><small>المصدر: NOAA GFS. الدرجة ليست احتمالا، ولا تستخدم لقرارات السلامة.</small></p>
<script>
const T=__TERRAIN__, R=__RESULTS__, L=__LEVELS__, B=__BORDERS__, G=__GRID__, C=__CITIES__;
const times=[...new Set(R.map(r=>r.valid_utc))], names=Object.keys(C), $=id=>document.getElementById(id);
$("slider").max=times.length-1;
names.forEach(n=>$("city").add(new Option(n,n)));
function height(n){const near=(a,v)=>a.reduce((b,x,i)=>Math.abs(x-v)<Math.abs(a[b]-v)?i:b,0);
  return T.z[near(T.y,C[n][0])][near(T.x,C[n][1])];}
const NAMES={spread:["فرق الندى","°"],wind:["الرياح"," م/ث"],low_cloud:["الغيوم المنخفضة","%"],inversion:["فرق حرارة 925","°"],
  td_minus_surface:["الندى ناقص حرارة السطح","°"],rh:["الرطوبة","%"],is_night:["ليل",""],onshore:["رياح من البحر",""],upslope_wind:["الصعود"," م/ث"]};
const ar=s=>s.replace(/\\((\\w+)=([^)]*)\\)/,(m,k,v)=>NAMES[k]?"("+NAMES[k][0]+": "+(k==="is_night"||k==="onshore"?(+v?"نعم":"لا"):v+NAMES[k][1])+")":m);
const best=r=>Math.max(...Object.values(r.fog).map(f=>f.score));
function draw(){
  const t=times[$("slider").value], rows=R.filter(r=>r.valid_utc===t);
  $("time").textContent=new Date(t).toLocaleString("ar-SA-u-ca-gregory",{timeZone:"Asia/Riyadh",dateStyle:"full",timeStyle:"short"})+" (توقيت السعودية)";
  const ground={type:"surface",x:T.x,y:T.y,z:T.z.map(r=>r.map(()=>0)),surfacecolor:T.color,cmin:-1500,cmax:9000,showscale:false,hoverinfo:"x+y",
    colorscale:[[0,"#1d5f99"],[0.13,"#1d5f99"],[0.14,"#4f8f4a"],[0.3,"#c9b26b"],[0.6,"#8c5a32"],[1,"#f2f2f2"]]};
  const points={type:"scatter3d",mode:"markers+text",x:rows.map(r=>C[r.city][1]),y:rows.map(r=>C[r.city][0]),
    z:rows.map(()=>0.26),text:rows.map(r=>r.city+" "+best(r)),textposition:rows.map(r=>({"الجبيل":"top center","الدمام":"top center","الأحساء":"middle left","الدوحة":"middle right"})[r.city]||"top center"),textfont:{color:"#fff",size:11},
    marker:{size:8,color:rows.map(best),cmin:0,cmax:100,colorscale:[[0,"#aaa"],[0.5,"#ffb000"],[1,"#e0218a"]]}};
  const Z=mb=>[925,850,700,500,300,200].indexOf(mb)+2;
  const COL={925:"#7dff7d",850:"#c8ff5a",700:"#ffe14d",500:"#ffad33",300:"#ff7ad9",200:"#c59bff"};
  const kind=l=>l.mb<=300&&l.kt>=70?["diamond","#ff4d4d"]:l.mb>=850&&l.kt>=25?["cross","#ffa500"]:l.rh>=80?["square","#18c6ff"]:l.rh<=30?["circle","#c98a3d"]:["circle","#bbb"];
  const note=l=>{const a=[l.rh>=80?"رطب (غيوم محتملة)":l.rh<=30?"جاف":"رطوبة متوسطة"];
    if(l.mb<=300&&l.kt>=70)a.push("تيار نفاث");else if(l.mb>=850&&l.kt>=25)a.push("رياح قوية");return a.join("، ");};
  const [x0,x1,y0,y1]=view?[47,53,23.5,28.5]:[32,62,10,35];
  [["all",!flat&&!view],["east",!flat&&view],["side",flat]].forEach(([id,a])=>$(id).style.background=a?"#ffb000":"#dde");
  const on=[...document.querySelectorAll(".band:checked")].flatMap(b=>b.value.split(",").map(Number));
  const inView=n=>C[n][1]>=x0&&C[n][1]<=x1&&C[n][0]>=y0&&C[n][0]<=y1;
  const border={type:"scatter3d",mode:"lines",hoverinfo:"skip",x:B.x,y:B.y,z:B.x.map(v=>v===null?null:0.24),line:{color:"#111",width:3}};
  const frames=L[t][names[0]].filter(l=>on.includes(l.mb)).map(l=>({type:"scatter3d",mode:"lines",hoverinfo:"skip",
    x:[x0,x1,x1,x0,x0],y:[y0,y0,y1,y1,y0],z:Array(5).fill(Z(l.mb)),line:{color:COL[l.mb],width:2},}));
  const rx=view?48:44.5, ry=view?26:25.5, shown=Object.keys(COL).map(Number).filter(m=>on.includes(m));
  const ruler={type:"scatter3d",mode:"lines+markers+text",hoverinfo:"skip",x:[rx,...shown.map(()=>rx)],y:[ry,...shown.map(()=>ry)],
    z:[0,...shown.sort((a,b)=>b-a).map(Z)],line:{color:"#fff",width:3},marker:{size:[0,...shown.map(()=>4)],color:["#fff",...shown.map(m=>COL[m])]},
    text:["",...shown.map(m=>"<b>"+m+"mb "+Math.round(L[t][names[0]].find(l=>l.mb===m).ft/100)/10+"k ft</b>")],
    textposition:"middle left",textfont:{size:11,color:["#fff",...shown.map(m=>COL[m])]}};
  const BANDS=["متوسطة 50+","مرتفعة 65+","مرتفعة جدا 80+"];
  const SHADE={rad:["#ffb3da","#ff4fae","#c4006a"],adv:["#cdb0ff","#9a5cf0","#5a12b8"],dust:["#ffd9a0","#ff9f2e","#b35a00"],rain:["#a8d8ff","#2f8cff","#0a3fb0"],thunder:["#ffb0b0","#ff4a4a","#a80000"],dust_gefs:["#ffd9a0","#ff9f2e","#b35a00"]};
  const KIND=$("kind").value, DB=["رؤية ≤5 كم","رؤية ≤3.5 كم","رؤية ≤2 كم"];
  const RB=["مطر ≥2 مم/3س","≥10 مم/3س (غزير)","≥25 مم/3س (غزير جدا)"], TB=["رعد محتمل (ضعيف)","رعد محتمل (متوسط)","رعد محتمل (قوي)"];
  const LAB={rad:BANDS.map(n=>"إشعاعي "+n),adv:BANDS.map(n=>"انجرافي "+n),dust:DB.map(n=>"غبار "+n),rain:RB,thunder:TB,dust_gefs:["غبار محتمل ≥100 µg/m³","غبار كثيف ≥200","غبار شديد ≥400"]};
  const TITLE={dust_gefs:"غبار GEFS-Aerosols: تركيز الغبار السطحي PM10 (الأغمق أكثف): ",dust:"غبار (الأغمق أقل رؤية): ",rain:"أمطار آخر 3 ساعات (الأغمق أغزر): ",thunder:"عواصف رعدية: CAPE + رطوبة وحركة صاعدة عند 700 hPa (الأضعف فوق 2000م) (الأغمق أقوى): "};
  const mesh=(k,b)=>{const x=[],y=[],i=[],j=[],q=[];((G[t][k]||[])[b]||[]).forEach(p=>{const s=x.length;
      for(let n=0;n<p.length;n+=2){x.push(p[n]);y.push(p[n+1]);}
      for(let n=1;n<p.length/2-1;n++){i.push(s);j.push(s+n);q.push(s+n+1);}});
    return {type:"mesh3d",x,y,z:x.map(()=>0.1+b*0.04+(k==="adv"?0.02:0)),i,j,k:q,color:SHADE[k][b],opacity:1,flatshading:true,
      lighting:{ambient:1,diffuse:0,specular:0},name:LAB[k][b],hoverinfo:"name"};};
  const DK=(KIND==="dust"&&G[t].dust_gefs)?"dust_gefs":KIND;  // غبار GEFS إن توفر وإلا تقدير CAMS
  const KS=KIND==="fog"?["rad","adv"]:[DK];
  const fogs=KS.flatMap(k=>[0,1,2].filter(b=>G[t][k]&&G[t][k][b]&&G[t][k][b].length).map(b=>mesh(k,b)));
  const key=k=>BANDS.map((n,b)=>'<span style="color:'+SHADE[k][b]+'">■</span> '+n).join(" · ");
  $("fognote").innerHTML=(KIND!=="fog"?TITLE[DK]+LAB[DK].map((n,b)=>'<span style="color:'+SHADE[DK][b]+'">■</span> '+n).join(" · ")+(G[t][DK]?"":"<br>لا بيانات لهذه الظاهرة في هذا الوقت"):"إشعاعي: "+key("rad")+"<br>انجرافي: "+key("adv"))+(fogs.length?"":"<br>لا توجد مناطق بهذه الدرجة في هذا الوقت");
  const air=names.filter(inView).flatMap(n=>L[t][n].filter(l=>l.ft>height(n)&&on.includes(l.mb)).map(l=>({n,...l})));
  const aloft={type:"scatter3d",mode:"markers",x:air.map(a=>C[a.n][1]),y:air.map(a=>C[a.n][0]),z:air.map(a=>Z(a.mb)),
    text:air.map(a=>a.n+" "+a.mb+"mb: "+note(a)),hoverinfo:"text",
    marker:{size:6,symbol:air.map(a=>kind(a)[0]),color:air.map(a=>kind(a)[1])}};
  const poles={type:"scatter3d",mode:"lines",hoverinfo:"skip",line:{color:"#ffffff",width:2},opacity:0.5,
    x:names.flatMap(n=>[C[n][1],C[n][1],null]),y:names.flatMap(n=>[C[n][0],C[n][0],null]),z:names.flatMap(()=>[0,7,null])};
  const city=$("city").value;
  $("levels").innerHTML="<h4>طبقات الجو فوق "+city+"</h4><table><tr><th>mb</th><th>قدم</th><th>الرطوبة</th><th>الرياح (عقدة)</th><th>الحالة</th></tr>"+
    [...L[t][city]].reverse().map(l=>l.ft>height(city)?"<tr><td>"+l.mb+"</td><td>"+l.ft+"</td><td>"+l.rh+"%</td><td>"+l.kt+"</td><td>"+note(l)+"</td></tr>":"").join("")+"</table>";
  if(flat){const pts=names.flatMap(n=>L[t][n].filter(l=>l.ft>height(n)&&on.includes(l.mb)).map(l=>({n,...l})));
    Plotly.react("section",[{type:"scatter",mode:"markers",x:pts.map(a=>a.n),y:pts.map(a=>Z(a.mb)),text:pts.map(note),hoverinfo:"x+text",
      marker:{size:16,symbol:pts.map(a=>kind(a)[0]),color:pts.map(a=>kind(a)[1])}}],
      {margin:{l:105,r:10,t:10,b:40},paper_bgcolor:"#0f1720",plot_bgcolor:"#0f1720",font:{color:"#eee"},
       xaxis:{categoryorder:"array",categoryarray:names,range:[-0.5,names.length-0.5]},
       yaxis:{range:[1.5,7.5],tickvals:shown.map(Z),ticktext:shown.map(m=>m+"mb "+L[t][names[0]].find(l=>l.mb===m).ft/1000+"k ft"),gridcolor:"#456"}},
      {responsive:true,displayModeBar:false});}
  const r=rows.find(r=>r.city===$("city").value);
  $("info").innerHTML=Object.entries(r.fog).map(([k,f])=>"<h4>"+k+": "+f.score+"/100</h4>"+
    f.support.map(s=>"<div>✅ <bdi>"+ar(s)+"</bdi></div>").join("")+f.inhibit.map(s=>"<div>❌ <bdi>"+ar(s)+"</bdi></div>").join("")).join("");
  Plotly.react("map",[ground,...fogs,border,points,...($("air").checked?[...frames,ruler,poles,aloft]:[])],{margin:{l:0,r:0,t:0,b:0},paper_bgcolor:"#0f1720",font:{color:"#eee"},showlegend:false,uirevision:1,
    scene:{xaxis:{title:{text:"الطول"},range:[x0,x1]},yaxis:{title:{text:"العرض"},range:[y0,y1]},zaxis:{title:{text:""},range:[0,7.4],showticklabels:false},
    aspectmode:"manual",aspectratio:{x:1.2,y:1,z:1.1},camera:{eye:{...HOME}}}},{responsive:true,displayModeBar:false});
}
const HOME=innerWidth>=820?{x:0,y:-1.5,z:1.05}:{x:0,y:-1.9,z:1.3};  // الشاشات الكبيرة ووضع سطح المكتب في الجوال: كاميرا أقرب فتملأ الخريطة الإطار
let view=0;
function setView(v){view=v;show(false);}
let flat=false;
function show(f){flat=f;$("map").style.display=f?"none":"block";$("section").style.display=f?"block":"none";
  $("zoom").style.display=f?"none":"flex";draw();if(!f)Plotly.Plots.resize("map");}
function side(){show(true);}
$("air").onchange=$("kind").onchange=()=>draw();
document.querySelectorAll(".band").forEach(b=>b.onchange=()=>draw());
function zoom(k){const cam=$("map")._fullLayout.scene._scene.getCamera(), e=cam.eye, c=cam.center;
  if(!k){Plotly.relayout("map",{"scene.camera":{eye:{...HOME},center:{x:0,y:0,z:0},up:{x:0,y:0,z:1}}});return;}
  const d=Math.hypot(e.x-c.x,e.y-c.y,e.z-c.z), f=Math.min(Math.max(d*k,0.3),4)/d;
  Plotly.relayout("map",{"scene.camera":{...cam,eye:{x:c.x+(e.x-c.x)*f,y:c.y+(e.y-c.y)*f,z:c.z+(e.z-c.z)*f}}});}
$("slider").oninput=$("city").onchange=draw;
$("slider").value=Math.max(0,times.findIndex(v=>new Date(v)>=Date.now()-5400000));
draw();
</script></body></html>"""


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
    for key, data in (("__TERRAIN__", ground), ("__GRID__", grid(results, ground, dust_pm_safe())), ("__RESULTS__", results),
                      ("__CITIES__", CITIES), ("__LEVELS__", levels(results)), ("__BORDERS__", borders())):
        html = html.replace(key, json.dumps(data, ensure_ascii=False))
    html = html.replace("__PLOTLY__", get_plotlyjs())
    Path("site").mkdir(exist_ok=True)
    Path("site/index.html").write_text(html, encoding="utf-8")
    print("تم إنشاء site/index.html")


if __name__ == "__main__":
    main()
