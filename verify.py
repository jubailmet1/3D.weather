"""يحفظ توقعات الضباب ورصد METAR، ويقارن بينهما في site/verify.html."""
import json, re
from datetime import datetime, timedelta, timezone
from pathlib import Path
import requests

STATIONS = {"الدمام": "OEDF", "الدوحة": "OTHH", "جدة": "OEJN",
            "الأحساء": "OEAH", "الجبيل": "OEJB"}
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
            log["forecasts"].setdefault(f"{r['city']}|{r['valid_utc']}", score)


def save_metars(log):
    r = requests.get(API, params={"ids": ",".join(STATIONS.values()),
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


def report(rows):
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
<table>{total}</table><table>{recent}</table></body></html>"""


def main():
    log = json.loads(LOG.read_text(encoding="utf-8")) if LOG.exists() else {
        "forecasts": {}, "obs": {}}
    save_forecasts(log, json.loads(Path("results.json").read_text(encoding="utf-8")))
    try:
        save_metars(log)
    except (requests.RequestException, ValueError) as e:
        print("تعذر جلب METAR:", e)
    LOG.parent.mkdir(exist_ok=True)
    LOG.write_text(json.dumps(log, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")
    rows = compare(log, datetime.now(timezone.utc))
    Path("site/verify.html").write_text(report(rows), encoding="utf-8")
    page = Path("site/index.html")
    link = '<p><a style="color:#8cf" href="verify.html">سجل التحقق من التوقعات</a></p>'
    page.write_text(page.read_text(encoding="utf-8").replace("</h3>", "</h3>" + link, 1), encoding="utf-8")
    stations = sorted({k.split("|")[0] for k in log["obs"]})
    print("توقعات:", len(log["forecasts"]), "رصدات:", len(log["obs"]), "محطات:", stations, "مقارنات:", len(rows))


if __name__ == "__main__":
    main()
