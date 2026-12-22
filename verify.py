"""يحفظ توقعات الضباب ورصد METAR، ويقارن بينهما في site/verify.html."""
import json, re
from datetime import datetime, timedelta, timezone
from pathlib import Path
import requests
from airports import AIRPORTS

STATIONS = {"الدمام": "OEDF", "الدوحة": "OTHH", "جدة": "OEJN",
            "الأحساء": "OEAH", "الجبيل": "OEJB"}
ALL_STATIONS = {c: a[0] for c, a in AIRPORTS.items()}  # للمطر والرعد والغبار
API = "https://aviationweather.gov/api/data/metar"
LOG = Path("data/log.json")
THRESHOLD = 50
# FG أو FZFG فقط: لا تشمل BR ولا VCFG ولا MIFG وأخواتها
FOG = re.compile(r"(?<!\S)(FZ)?FG(?!\S)")
KSA = timezone(timedelta(hours=3))


def save_forecasts(log, results):
    """يحفظ أول توقع بمهلة 12-24 ساعة لكل مدينة ووقت."""
    cycle = datetime.fromisoformat(min(r["valid_utc"] for r in results))
    for r in results:
        lead = (datetime.fromisoformat(r["valid_utc"]) - cycle).total_seconds() / 3600
        if 12 <= lead <= 24:
            score = max(f["score"] for f in r["fog"].values())
            key = f"{r['city']}|{r['valid_utc']}"
            if key not in log["forecasts"]:
                log["forecasts"][key] = score
                log.setdefault("fvals", {})[key] = r["values"]


def save_storm(log):
    """يحفظ توقع المطر (مم/3س) ومؤشر الرعد بمهلة 12-24 ساعة لكل مدينة، دون حكم مسبق على العتبة."""
    p = Path("storm.json")
    if not p.exists():
        return
    data = json.loads(p.read_text(encoding="utf-8"))
    if not data:
        return
    cycle = datetime.fromisoformat(min(data))
    for valid, cities in data.items():
        lead = (datetime.fromisoformat(valid) - cycle).total_seconds() / 3600
        if 12 <= lead <= 24:
            for city, d in cities.items():
                log.setdefault("storm", {}).setdefault(f"{city}|{valid}", d)


def wx_flags(raw):
    body = re.split(r" (?:TEMPO|BECMG|NOSIG|RMK)", raw)[0]
    rain = ts = False
    for t in body.split():
        if t.startswith("VC"):
            continue
        c = t.lstrip("+-")
        rain |= bool(re.fullmatch(r"(SH|TS|FZ)?(DZ|RA)+(SN)?", c))
        ts |= c.startswith("TS") and len(c) <= 6
    return rain, ts


RAIN_T, TS_T, DUST_T = (0.5, 1.0, 2.0), (20, 40, 60), (60, 100, 150, 200, 300)
DUSTWX = re.compile(r"(BL|DR)?(DU|SA)|DS|SS")


def dust_flag(raw):
    body = re.split(r" (?:TEMPO|BECMG|NOSIG|RMK)", raw)[0]
    return any(DUSTWX.fullmatch(t.lstrip("+-")) for t in body.split() if not t.startswith("VC"))


def storm_report(log, now):
    """مطر: رصد RA خلال 3 ساعات قبل وقت الصلاحية. رعد: TS خلال 90 دقيقة. جداول عند عدة عتب."""
    rows = []
    for key, d in log.get("storm", {}).items():
        city, valid = key.split("|")
        t = datetime.fromisoformat(valid)
        if t + timedelta(minutes=90) > now or city not in ALL_STATIONS:
            continue
        st = ALL_STATIONS[city]
        obs = [(int(k.split("|")[1]), o["raw"]) for k, o in log["obs"].items() if k.split("|")[0] == st]
        rn = [wx_flags(r)[0] for ts_, r in obs if t.timestamp() - 10800 <= ts_ <= t.timestamp()]
        th = [wx_flags(r)[1] for ts_, r in obs if abs(ts_ - t.timestamp()) <= 5400]
        du = [dust_flag(r) for ts_, r in obs if abs(ts_ - t.timestamp()) <= 5400]
        rows.append((d.get("rain"), any(rn) if rn else None, d.get("ts") if d.get("v") == 2 else None, any(th) if th else None,
                     d.get("dust"), any(du) if du else None))
    def table(idx, vals, label):
        out = f"<tr><th>{label}</th><th>إصابة</th><th>إنذار كاذب</th><th>فاتنا</th><th>نفي صحيح</th></tr>"
        for th_ in vals:
            use = [r for r in rows if r[idx] is not None and r[idx + 1] is not None]
            tp = sum(r[idx] >= th_ and r[idx + 1] for r in use)
            fp = sum(r[idx] >= th_ and not r[idx + 1] for r in use)
            fn = sum(r[idx] < th_ and r[idx + 1] for r in use)
            tn = sum(r[idx] < th_ and not r[idx + 1] for r in use)
            out += f"<tr><td>{th_}</td><td>{tp}</td><td>{fp}</td><td>{fn}</td><td>{tn}</td></tr>"
        return out
    n = sum(1 for r in rows if r[0] is not None and r[1] is not None)
    m = sum(1 for r in rows if r[2] is not None and r[3] is not None)
    k = sum(1 for r in rows if r[4] is not None and r[5] is not None)
    return (f"<h3>المطر والرعد: التوقع مقابل METAR (تسجيل حي)</h3><p>مقارنات المطر: {n}، الرعد: {m}. "
            f"الحوادث نادرة فالعدد القليل لا يكفي للحكم. جدول الرعد يبدأ من نسخة المؤشر المشروطة بالمطر.</p>"
            f"<table>{table(0, RAIN_T, 'عتبة المطر (مم/3س)')}</table><table>{table(2, TS_T, 'عتبة مؤشر الرعد')}</table>"
            f"<h3>الغبار (GEFS PM10 µg/m³) مقابل METAR: DU وSA وDS وSS</h3><p>مقارنات الغبار: {k}.</p>"
            f"<table>{table(4, DUST_T, 'عتبة الغبار µg/m³')}</table>")


def save_metars(log):
    r = requests.get(API, params={"ids": ",".join({*STATIONS.values(), *ALL_STATIONS.values()}),
                                  "format": "json", "hours": 48}, timeout=60)
    r.raise_for_status()
    for m in (r.json() if r.status_code != 204 else []):
        raw = m["rawOb"].split(" RMK")[0]
        body = re.split(r" (?:TEMPO|BECMG|NOSIG)", raw)[0]  # دون توقع الاتجاه
        log["obs"][f"{m['icaoId']}|{int(m['obsTime'])}"] = {
            "fog": bool(FOG.search(body)), "raw": m["rawOb"]}


def compare(log, now):
    rows = []
    for key, score in log["forecasts"].items():
        city, valid = key.split("|")
        t = datetime.fromisoformat(valid)
        if t + timedelta(minutes=90) > now:
            continue
        near = [o for k, o in log["obs"].items()
                if k.split("|")[0] == STATIONS[city]
                and abs(int(k.split("|")[1]) - t.timestamp()) <= 5400]
        if not near:
            continue  # لا رصد: لا تحسب
        said, saw = score >= THRESHOLD, any(o["fog"] for o in near)
        kind = ("إصابة" if saw else "إنذار كاذب") if said else (
            "ضباب فاتنا" if saw else "نفي صحيح")
        rows.append((t, city, score, saw, kind))
    return sorted(rows, reverse=True)


WIND = re.compile(r"(VRB|\d{3})\d{2}(G\d{2})?KT")
DUST = re.compile(r"(DU|SA|DS|SS)")


def parse_obs(raw):
    """رؤية (متر) وفئة الظاهرة من نص METAR."""
    tokens = re.split(r" (?:TEMPO|BECMG|NOSIG|RMK)", raw)[0].split()
    vis = 10000 if "CAVOK" in tokens else None
    for i, t in enumerate(tokens):
        if WIND.fullmatch(t):
            for u in tokens[i + 1:i + 3]:
                if u.isdigit() and len(u) == 4:
                    vis = int(u)
                    break
            break
    wx = [t for t in tokens if re.fullmatch(r"[-+]?(VC|MI|BC|DR|BL|FZ)?(FG|BR|DU|SA|HZ|FU|DS|SS)", t)]
    if any("FG" in t and not t.startswith(("VC", "MI", "BC")) for t in wx):
        cat = "ضباب"
    elif any(DUST.search(t) for t in wx):
        cat = "غبار"
    elif any("BR" in t for t in wx):
        cat = "شابورة"
    elif any(("HZ" in t or "FU" in t) for t in wx):
        cat = "سديم"
    else:
        cat = "صحو"
    return vis, cat


PRED = {"FG": "ضباب", "BR": "شابورة", "BLDU": "غبار", "DU": "غبار", "HZ": "سديم", "FU": "سديم", "SKC": "صحو"}


def compare_phen(log, now):
    rows = []
    for key, f in log.get("phen", {}).items():
        city, valid = key.split("|")
        t = datetime.fromisoformat(valid)
        if t + timedelta(minutes=90) > now:
            continue
        near = sorted(((abs(int(k.split("|")[1]) - t.timestamp()), o) for k, o in log["obs"].items()
                       if k.split("|")[0] == STATIONS[city] and abs(int(k.split("|")[1]) - t.timestamp()) <= 5400),
                      key=lambda x: x[0])
        if near:
            vis, cat = parse_obs(near[0][1]["raw"])
            rows.append((t, city, f["vis"], vis, PRED.get(f["code"], "سديم"), cat, f.get("vis_c")))
    return sorted(rows, reverse=True)


def phen_report(rows):
    cats = ["صحو", "سديم", "شابورة", "غبار", "ضباب"]
    tr = lambda cells, tag="td": "<tr>" + "".join(f"<{tag}>{c}</{tag}>" for c in cells) + "</tr>"
    conf = tr(["المتوقع ↓ المرصود →", *cats], "th")
    for p in cats:
        conf += tr([p, *(sum(1 for r in rows if r[4] == p and r[5] == o) for o in cats)])
    errs = [abs(min(r[2], 10) - min(r[3] / 1000, 10)) for r in rows if r[3] is not None]
    mae = f"{sum(errs) / len(errs):.1f}" if errs else "-"
    ec_ = [abs(min(r[6], 10) - min(r[3] / 1000, 10)) for r in rows if r[3] is not None and r[6] is not None]
    mae_c = f"{sum(ec_) / len(ec_):.1f} (من {len(ec_)})" if ec_ else "-"
    eg_ = [abs(min(r[2], 10) - min(r[3] / 1000, 10)) for r in rows if r[3] is not None and r[6] is not None]
    mae_g = f"{sum(eg_) / len(eg_):.1f}" if eg_ else "-"
    recent = tr(["الوقت", "المدينة", "رؤية متوقعة", "رؤية مرصودة", "متوقع", "مرصود"], "th")
    for t, city, pv, ov, pc, oc, _vc in rows[:60]:
        recent += tr([f"{t.astimezone(KSA):%d/%m %H:%M}", city, pv, "-" if ov is None else round(ov / 1000, 1), pc, oc])
    return f"<h3>الرؤية والظاهرة: التوقع مقابل METAR</h3><p>عدد المقارنات: {len(rows)}. متوسط خطأ الرؤية (بحد أقصى 10 كم): {mae} كم.</p><p>مقارنة المصدرين على نفس الحالات: GEFS {mae_g} كم مقابل CAMS {mae_c} كم (الأقل أفضل).</p><table>{conf}</table><table>{recent}</table>"


def report(rows, phen=""):
    kinds = ["إصابة", "إنذار كاذب", "ضباب فاتنا", "نفي صحيح"]
    row = lambda cells, tag="td": "<tr>" + "".join(f"<{tag}>{c}</{tag}>" for c in cells) + "</tr>"
    total = row(["المدينة", *kinds], "th")
    for city in [*STATIONS, "الكل"]:
        mine = [r for r in rows if city in (r[1], "الكل")]
        total += row([city, *(sum(r[4] == k for r in mine) for k in kinds)])
    recent = row(["الوقت (السعودية)", "المدينة", "الدرجة", "رصد ضباب", "النتيجة"], "th")
    for t, city, score, saw, kind in rows[:80]:
        recent += row([f"{t.astimezone(KSA):%d/%m %H:%M}", city, score,
                       "نعم" if saw else "لا", kind])
    return f"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>سجل التحقق</title>
<style>body{{font-family:sans-serif;background:#0f1720;color:#eee;padding:8px}}a{{color:#8cf}}
table{{width:100%;border-collapse:collapse;font-size:13px;text-align:center;margin:10px 0}}
td,th{{border:1px solid #456;padding:4px}}</style></head><body>
<a href="index.html">العودة للخريطة</a><h3>التوقع مقابل رصد METAR</h3>
<p>التوقع: مهلة 12-24 ساعة، ودرجة {THRESHOLD} فأعلى تعني ضبابا. الرصد: FG خلال 90 دقيقة.
عدد المقارنات: {len(rows)}. العدد القليل لا يكفي للحكم.</p>
<table>{total}</table><table>{recent}</table>{phen}</body></html>"""


def main():
    log = json.loads(LOG.read_text(encoding="utf-8")) if LOG.exists() else {
        "forecasts": {}, "obs": {}}
    save_forecasts(log, json.loads(Path("results.json").read_text(encoding="utf-8")))
    save_storm(log)
    try:
        save_metars(log)
    except (requests.RequestException, ValueError) as e:
        print("تعذر جلب METAR:", e)
    LOG.parent.mkdir(exist_ok=True)
    LOG.write_text(json.dumps(log, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")
    rows = compare(log, datetime.now(timezone.utc))
    Path("site/verify.html").write_text(report(rows, phen_report(compare_phen(log, datetime.now(timezone.utc)))
                                                      + storm_report(log, datetime.now(timezone.utc))), encoding="utf-8")
    page = Path("site/index.html")
    link = '<p><a style="color:#8cf" href="verify.html">سجل التحقق من التوقعات</a></p>'
    bt = Path("data/backtest.html")
    if bt.exists():  # نتيجة الاختبار على الأحداث الماضية (من workflow منفصل)
        Path("site/backtest.html").write_text(bt.read_text(encoding="utf-8"), encoding="utf-8")
        link += '<p><a style="color:#8cf" href="backtest.html">اختبار على أحداث ماضية</a></p>'
    page.write_text(page.read_text(encoding="utf-8").replace("</h3>", "</h3>" + link, 1), encoding="utf-8")
    stations = sorted({k.split("|")[0] for k in log["obs"]})
    print("توقعات:", len(log["forecasts"]), "رصدات:", len(log["obs"]), "محطات:", stations, "مقارنات:", len(rows))


if __name__ == "__main__":
    main()
