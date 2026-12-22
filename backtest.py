"""اختبار على أحداث ماضية: توقعات GFS المؤرشفة (AWS) مقابل رصد METAR المؤرشف (Iowa Mesonet).
يختبر الضباب والمطر والرعد، والغبار من GEFS-Aerosols (أرشيف NOAA على AWS دون حساب)."""
import csv, io, json, re, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import requests
import eccodes as ec
from download import variables
from fog_score import score_fog
from make_map import thunder_index, gate_thunder

S3 = "https://noaa-gfs-bdp-pds.s3.amazonaws.com"
GEFS = "https://noaa-gefs-pds.s3.amazonaws.com"
MESONET = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
UTC = timezone.utc
KSA = timezone(timedelta(hours=3))
# الاسم: (عرض, طول, قطاع رياح البحر أو None). رمز ICAO هو المفتاح
POINTS = {"OEJN": ("جدة", 21.68, 39.16, (200, 340)), "OEMA": ("المدينة", 24.55, 39.70, None),
          "OERK": ("الرياض", 24.96, 46.70, None), "OEGS": ("القصيم", 26.30, 43.77, None),
          "OKKK": ("الكويت", 29.23, 47.97, None), "OEDF": ("الدمام", 26.47, 49.80, (0, 135)),
          "OEAH": ("الأحساء", 25.29, 49.49, None), "OTHH": ("الدوحة", 25.27, 51.61, (330, 120)),
          "OEJB": ("الجبيل", 27.04, 49.41, (0, 120)), "OEHL": ("حائل", 27.44, 41.69, None),
          "OERR": ("عرعر", 30.90, 41.14, None), "OERF": ("رفحاء", 29.63, 43.49, None),
          # مرتفعات الجنوب والغرب: لاختبار الرعد الديناميكي عند تضاريس عالية (أبها 2200م)
          "OEAB": ("أبها", 18.24, 42.66, None), "OETF": ("الطائف", 21.48, 40.54, None),
          "OENG": ("نجران", 17.61, 44.42, None), "OEGN": ("جازان", 16.90, 42.59, None),
          "OEBA": ("الباحة", 20.30, 41.63, None)}
# أحداث ذكرتها الأخبار (التاريخ كما في المصدر). كل حدث يُضاف له يوم قبله بأسبوع وبعده بأسبوع كضوابط.
EVENTS = [("أمطار غزيرة (جدة وشمال المملكة)", "2025-12-09"), ("أمطار ورعد وبرد (مكة وجدة)", "2025-01-06"),
          ("عاصفة غبار (القصيم والرياض والكويت)", "2025-05-04"), ("عاصفة غبار (اليوم الثاني)", "2025-05-05"),
          ("ضباب كثيف (مطار الكويت)", "2025-11-09"), ("ضباب مع إنذار أحمر (الشرقية)", "2026-09-27")]
THRESH = {"fog": 50, "rain": 2.0, "ts": 20, "dust": 150.0, "dustaod": 0.3}
NAMES = {"fog": "ضباب", "rain": "مطر (≥2 مم/3س)", "ts": "رعد (مؤشر ≥20)",
         "dust": "غبار سطحي (PM10 غبار ≥150 µg/m3)", "dustaod": "غبار (عمق بصري ≥0.3)"}

WANT = {("TMP", "2 m above ground"), ("DPT", "2 m above ground"), ("RH", "2 m above ground"),
        ("UGRD", "10 m above ground"), ("VGRD", "10 m above ground"), ("LCDC", "low cloud layer"),
        ("TMP", "925 mb"), ("TMP", "surface"), ("CAPE", "surface"), ("CIN", "surface"),
        ("PWAT", "entire atmosphere (considered as a single layer)"),
        # حقول ديناميكية للرعد في الشمال (CAPE السطحي يفوّته): برودة وعدم استقرار وحركة صاعدة وطاقة علوية
        ("TMP", "700 mb"), ("TMP", "500 mb"), ("RH", "700 mb"), ("RH", "850 mb"), ("VVEL", "700 mb"),
        ("UGRD", "500 mb"), ("VGRD", "500 mb"), ("ABSV", "500 mb"), ("LFTX", "500-1000 mb"),
        ("4LFTX", "180-0 mb above ground"), ("HLCY", "3000-0 m above ground")}


def select(idx_text):
    """من فهرس GRIB: نطاقات البايت للرسائل المطلوبة (المطر المتراكم بمدى 3 ساعات تماما)."""
    rows = []
    for line in idx_text.strip().splitlines():
        p = line.split(":")
        if len(p) >= 6:
            rows.append((int(p[1]), p[3], p[4], p[5]))
    out = []
    for i, (off, var, lev, fc) in enumerate(rows):
        ok = (var, lev) in WANT
        m = re.fullmatch(r"(\d+)-(\d+) hour acc fcst", fc)
        if var == "APCP" and lev == "surface" and m and int(m[2]) - int(m[1]) == 3:
            ok = True
        if ok:
            out.append((off, rows[i + 1][0] - 1 if i + 1 < len(rows) else None))
    return out


def get(session, url, **kw):
    for attempt in range(3):
        try:
            r = session.get(url, timeout=120, **kw)
            if r.status_code == 404:
                return r
            r.raise_for_status()
            return r
        except requests.RequestException:
            if attempt == 2:
                raise
            time.sleep(5)


def download(session, cycle, hour, dest="bt.grib2"):
    base = f"{S3}/gfs.{cycle:%Y%m%d}/{cycle:%H}/atmos/gfs.t{cycle:%H}z.pgrb2.0p25.f{hour:03d}"
    r = get(session, base + ".idx")
    if r.status_code == 404:
        return False
    ranges = select(r.text)
    if not ranges:
        return False
    data = b""
    for a, b in ranges:
        data += get(session, base, headers={"Range": f"bytes={a}-{b if b else ''}"}).content
    Path(dest).write_bytes(data)
    return True


def read_points(path="bt.grib2"):
    out = {k: {} for k in POINTS}
    with open(path, "rb") as f:
        while (g := ec.codes_grib_new_from_file(f)) is not None:
            key = (ec.codes_get(g, "shortName"), ec.codes_get(g, "typeOfLevel"))
            if key[0] == "tp":
                key = ("tp", str(ec.codes_get(g, "stepRange")))
            lvl = ec.codes_get(g, "level")
            for icao, (_, lat, lon, _) in POINTS.items():
                val = ec.codes_grib_find_nearest(g, lat, lon)[0].value
                out[icao][("aux", key[0], lvl)] = val  # كل الحقول بالمستوى، لتحليل الرعد لاحقا
                if key[1] == "isobaricInhPa" and lvl != 925:
                    continue  # 925 وحده يغذي مفتاح الانقلاب الحراري كما كان
                out[icao][key] = val
                if key[0] in ("cape", "cin", "pwat"):  # نوع المستوى يختلف بين الإصدارات؛ نعتمد الاسم فقط
                    sn = "mucape" if key[0] == "cape" and key[1] != "surface" else key[0]
                    out[icao][("sn", sn)] = val
            ec.codes_release(g)
    return out


def dust_rows(idx_text):
    rows = []
    for line in idx_text.strip().splitlines():
        p = line.split(":")
        if len(p) >= 6:
            rows.append((int(p[1]), p[3], line))
    return rows


def get_dust(session, cycle, lead):
    """غبار GEFS-Aerosols: تركيز الغبار السطحي PM10 (µg/m3) وعمق الغبار البصري 550nm لكل مطار."""
    ymd, hh = f"{cycle:%Y%m%d}", f"{cycle:%H}"
    key = f"gefs.{ymd}/{hh}/chem/pgrb2ap25/gefs.chem.t{hh}z.a2d_0p25.f{lead:03d}.grib2"
    r = get(session, f"{GEFS}/{key}.idx")
    if r.status_code == 404:
        return None
    rows = dust_rows(r.text)
    wants = {"dust": lambda v, ln: v == "PMTC" and "aerosol=Dust dry" in ln,
             "dustaod": lambda v, ln: v == "AOTK" and "aerosol=Dust dry" in ln and "5.45e-07" in ln}
    out = {k: {} for k in wants}
    for name, ok in wants.items():
        for i, (off, var, line) in enumerate(rows):
            if ok(var, line):
                end = rows[i + 1][0] - 1 if i + 1 < len(rows) else ""
                blob = get(session, f"{GEFS}/{key}", headers={"Range": f"bytes={off}-{end}"}).content
                Path("dust.grib2").write_bytes(blob)
                with open("dust.grib2", "rb") as f:
                    g = ec.codes_grib_new_from_file(f)
                    for icao, (_, lat, lon, _) in POINTS.items():
                        v = ec.codes_grib_find_nearest(g, lat, lon)[0].value
                        out[name][icao] = v  # PMTC بوحدة µg/m3 أصلا (تحققنا من القيم)
                    ec.codes_release(g)
                break
    return out


def predict(p, sector, when):
    """درجات التوقع من حقول GFS لنقطة: ضباب، مطر 3س بالمم، مؤشر رعد."""
    s = score_fog(variables(p, sector, when))
    s.pop("جبلي", None)
    rain = next((v for k, v in p.items() if len(k) == 2 and k[0] == "tp" and re.fullmatch(r"(\d+)-(\d+)", k[1])
                 and int(k[1].split("-")[1]) - int(k[1].split("-")[0]) == 3), None)
    thunder = None
    if all(("sn", k) in p for k in ("cape", "cin", "pwat")):
        thunder = thunder_index(p["sn", "cape"], p["sn", "cin"], p["sn", "pwat"], None,
                                p.get(("aux", "r", 700)), p.get(("aux", "w", 700)))
    if thunder is not None:
        thunder = gate_thunder(thunder, rain)
    return {"fog": max(x["score"] for x in s.values()), "rain": rain, "ts": thunder}


def flags(raw):
    body = re.split(r" (?:TEMPO|BECMG|NOSIG|RMK)", raw)[0]
    f = {"fog": False, "rain": False, "ts": False, "dust": False}
    for t in body.split():
        if t.startswith("VC"):
            continue
        c = t.lstrip("+-")
        f["fog"] |= c in ("FG", "FZFG")
        f["rain"] |= bool(re.fullmatch(r"(SH|TS|FZ)?(DZ|RA)+(SN)?", c))
        f["ts"] |= c.startswith("TS") and len(c) <= 6
        f["dust"] |= c in ("DU", "SA", "BLDU", "BLSA", "DRDU", "DRSA", "DS", "SS")
    return f


def load_metars(session, first, last):
    """رصد METAR لكل المحطات للمدة كلها من Iowa Mesonet: icao -> [(epoch, raw)]."""
    obs = {}
    end = last + timedelta(days=1)
    for icao in POINTS:
        params = [("station", icao), ("data", "metar"), ("year1", first.year), ("month1", first.month),
                  ("day1", first.day), ("year2", end.year), ("month2", end.month), ("day2", end.day),
                  ("tz", "Etc/UTC"), ("format", "onlycomma"), ("latlon", "no"), ("missing", "M"),
                  ("trace", "T"), ("direct", "no"), ("report_type", "3"), ("report_type", "4")]
        rows = []
        try:
            r = get(session, MESONET, params=params)
            for row in csv.DictReader(io.StringIO(r.text)):
                if row.get("metar") and row["metar"] != "M":
                    t = datetime.strptime(row["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
                    rows.append((t.timestamp(), row["metar"]))
        except (requests.RequestException, KeyError, ValueError) as e:
            print("تعذر رصد", icao, e.__class__.__name__)
        obs[icao] = rows
        print("رصدات", icao, len(rows))
        time.sleep(2)
    return obs


def days_to_test():
    days = {}
    for name, d in EVENTS:
        day = datetime.strptime(d, "%Y-%m-%d").date()
        days[day] = name
        for k in (-7, 7):
            days.setdefault(day + timedelta(days=k), "ضابط (يوم عادي افتراضيا)")
    return dict(sorted(days.items()))


def evaluate(pred, obs_rows, t, kind):
    """(هل يوجد رصد للمقارنة، هل رُصدت الظاهرة) ضمن نافذة الوقت."""
    lo, hi = (t - 10800, t) if kind == "rain" else (t - 5400, t + 5400)
    inside = [raw for ts, raw in obs_rows if lo <= ts <= hi]
    if not inside:
        return None, ""
    hit = [raw for raw in inside if flags(raw)["dust" if kind.startswith("dust") else kind]]
    return bool(hit), (hit or inside)[0]


def run():
    session = requests.Session()
    days = days_to_test()
    obs = load_metars(session, min(days), max(days))
    rows, notes = [], []
    for day, label in days.items():
        for hour in range(0, 24, 3):
            t = datetime(day.year, day.month, day.day, hour, tzinfo=UTC)
            cycle = (t - timedelta(hours=12)).replace(hour=((t - timedelta(hours=12)).hour // 6) * 6)
            lead = int((t - cycle).total_seconds() // 3600)
            try:
                if not download(session, cycle, lead):
                    notes.append(f"لا ملف GFS: {cycle:%Y-%m-%d %HZ} f{lead:03d}")
                    continue
                points = read_points()
            except (requests.RequestException, ValueError, KeyError) as e:
                notes.append(f"فشل {t:%Y-%m-%d %HZ}: {e.__class__.__name__}")
                continue
            dcycle = (t - timedelta(hours=12)).replace(hour=((t - timedelta(hours=12)).hour // 12) * 12)
            dlead = int((t - dcycle).total_seconds() // 3600)
            try:
                dust = get_dust(session, dcycle, dlead)
            except (requests.RequestException, ValueError, KeyError, ec.CodesInternalError) as e:
                dust = None
                notes.append(f"فشل غبار {t:%Y-%m-%d %HZ}: {e.__class__.__name__}")
            if dust is None:
                notes.append(f"لا ملف غبار: {dcycle:%Y-%m-%d %HZ} f{dlead:03d}")
            for icao, (name, _, _, sector) in POINTS.items():
                try:
                    pr = predict(points[icao], sector, t)
                    pp = points[icao]
                    pr["fogaux"] = {n: round(pp[k], 3) for n, k in (
                        ("t2", ("2t", "heightAboveGround")), ("d2", ("2d", "heightAboveGround")),
                        ("rh2", ("2r", "heightAboveGround")), ("u10", ("10u", "heightAboveGround")),
                        ("v10", ("10v", "heightAboveGround")), ("lcc", ("lcc", "lowCloudLayer")),
                        ("t925", ("t", "isobaricInhPa")), ("ts", ("t", "surface"))) if k in pp}
                    pr["aux"] = {f"{k[1]}@{k[2]}": round(v, 4) for k, v in points[icao].items()
                                 if k[0] == "aux" and v == v and abs(v) < 1e9
                                 and k[1] in ("t", "r", "w", "u", "v", "absv", "lftx", "4lftx", "hlcy", "cape", "cin", "pwat")}
                    if dust:
                        pr["dust"], pr["dustaod"] = dust["dust"].get(icao), dust["dustaod"].get(icao)
                    else:
                        pr["dust"] = pr["dustaod"] = None
                except KeyError as e:
                    notes.append(f"حقل ناقص {e} في {name}")
                    continue
                for kind, limit in THRESH.items():
                    if kind == "aux" or pr[kind] is None:
                        continue
                    seen, raw = evaluate(pr[kind], obs.get(icao, []), t.timestamp(), kind)
                    if seen is None:
                        continue
                    rows.append({"day": str(day), "label": label, "t": t.astimezone(KSA).strftime("%d/%m %H:%M"),
                                 "point": name, "kind": kind, "value": round(pr[kind], 1),
                                 "pred": pr[kind] >= limit, "obs": seen, "raw": raw[:90],
                                 **({"aux": pr["aux"]} if kind == "ts" else {"aux": pr["fogaux"]} if kind == "fog" else {})})
        print("انتهى", day, "صفوف", len(rows))
    dust_seen = sum(1 for icao in obs for _, raw in obs[icao] if flags(raw)["dust"])
    return rows, sorted(set(notes))[:30], dust_seen


def tally(rows, kind, label=None):
    c = {"hit": 0, "false": 0, "miss": 0, "neg": 0}
    for r in rows:
        if r["kind"] != kind or (label and r["label"] != label):
            continue
        c["hit" if r["pred"] and r["obs"] else "false" if r["pred"] else "miss" if r["obs"] else "neg"] += 1
    n = sum(c.values())
    c["pod"] = f"{100 * c['hit'] / (c['hit'] + c['miss']):.0f}%" if c["hit"] + c["miss"] else "-"
    c["far"] = f"{100 * c['false'] / (c['hit'] + c['false']):.0f}%" if c["hit"] + c["false"] else "-"
    c["n"] = n
    return c


def page(rows, notes, dust_seen):
    tr = lambda cells, tag="td": "<tr>" + "".join(f"<{tag}>{x}</{tag}>" for x in cells) + "</tr>"
    head = tr(["الظاهرة", "مقارنات", "إصابة", "إنذار كاذب", "فاتنا", "نفي صحيح", "نسبة الكشف", "نسبة الإنذار الكاذب"], "th")
    summary = head + "".join(tr([NAMES[k], c["n"], c["hit"], c["false"], c["miss"], c["neg"], c["pod"], c["far"]])
                             for k in THRESH for c in [tally(rows, k)])
    labels = sorted({r["label"] for r in rows})
    by_day = ""
    for lb in labels:
        by_day += f"<h4>{lb}</h4><table>{head}" + "".join(
            tr([NAMES[k], c["n"], c["hit"], c["false"], c["miss"], c["neg"], c["pod"], c["far"]])
            for k in THRESH for c in [tally(rows, k, lb)] if c["n"]) + "</table>"
    detail = tr(["اليوم", "الوقت", "النقطة", "الظاهرة", "قيمة التوقع", "توقع", "رصد", "METAR"], "th")
    for r in [r for r in rows if r["pred"] or r["obs"]][:250]:
        detail += tr([r["day"], r["t"], r["point"], NAMES[r["kind"]], r["value"],
                      "نعم" if r["pred"] else "لا", "نعم" if r["obs"] else "لا", f'<bdi dir="ltr">{r["raw"]}</bdi>'])
    note = "<br>".join(notes) or "لا ملاحظات"
    return f"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>اختبار على أحداث ماضية</title>
<style>body{{font-family:sans-serif;background:#0f1720;color:#eee;padding:8px}}a{{color:#8cf}}
table{{width:100%;border-collapse:collapse;font-size:12px;text-align:center;margin:8px 0}}td,th{{border:1px solid #456;padding:3px}}</style></head><body>
<a href="index.html">العودة للخريطة</a><h3>اختبار على أحداث ماضية</h3>
<p style="font-size:13px">توقعات GFS مؤرشفة بمهلة 12-15 ساعة، مقابل METAR. أحداث من الأخبار مع يومين ضابطين لكل حدث (قبله وبعده بأسبوع).
المقارنة عند نقاط المطارات فقط. لا يُختبر الغبار هنا، ورُصدت {dust_seen} رصدة غبار/رمال في المدة. الضباب الانجرافي لا يعمل خارج المدن الخمسة. العينة صغيرة ولا تكفي لتعديل العتبات وحدها.</p>
<table>{summary}</table>{by_day}<h4>الحالات التي توقعناها أو رُصدت</h4><table>{detail}</table>
<p style="font-size:12px">ملاحظات التشغيل:<br>{note}</p></body></html>"""


def main():
    rows, notes, dust_seen = run()
    Path("data").mkdir(exist_ok=True)
    Path("data/backtest.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    Path("data/backtest.html").write_text(page(rows, notes, dust_seen), encoding="utf-8")
    print({k: tally(rows, k) for k in THRESH}, notes[:5])


if __name__ == "__main__":
    main()
