"""حساب درجة ملاءمة الضباب (0-100) لكل نوع. الدرجة ليست احتمالا إحصائيا."""
import operator
from pathlib import Path
import yaml

OPS = {"<=": operator.le, ">=": operator.ge, "<": operator.lt, ">": operator.gt,
       "==": operator.eq, "between": lambda v, r: r[0] <= v <= r[1]}
RULES = yaml.safe_load((Path(__file__).parent / "fog_rules.yaml").read_text(encoding="utf-8"))


# مدى التدرج: خارج العتبة بهذا المقدار يصبح الدعم صفرا
RAMP = {"spread": 2, "wind": 2, "low_cloud": 25,
        "td_minus_surface": 2, "rh": 5}


def credit(rule, value):
    var, op, limit = rule[:3]
    if OPS[op](value, limit):
        return 1.0
    if var not in RAMP:
        return 0.0
    edges = limit if op == "between" else [limit]
    return max(0.0, 1 - min(abs(value - e) for e in edges) / RAMP[var])


def evaluate(rule, data):
    var, op, limit, weight, label = rule
    value = data.get(var)
    if value is None or value != value:  # مفقود أو NaN
        return None
    return OPS[op](value, limit), weight, f"{label} ({var}={value})"


def score_type(rules, data):
    got = total = penalty = 0
    good, bad, missing = [], [], []
    blocked = False
    for group in ("required", "support", "inhibit"):
        for rule in rules.get(group, []):
            result = evaluate(rule, data)
            if group == "support":
                total += rule[3]
            if result is None:
                missing.append(rule[0])
                continue
            met, weight, text = result
            if group == "required" and not met:
                blocked = True
                bad.append("شرط غير متحقق: " + text)
            elif group == "support":
                part = credit(rule, data[rule[0]])
                got += weight * part
                if part > 0:
                    good.append(text if met else "جزئيا: " + text)
            elif group == "inhibit" and met:
                penalty += weight
                bad.append(text)
    score = 0 if blocked else max(0, round(100 * (got - penalty) / total))
    return {"score": score, "support": good, "inhibit": bad,
            "missing": sorted(set(missing))}


def score_fog(data):
    return {r["name"]: score_type(r, data) for r in RULES.values()}


if __name__ == "__main__":
    # مثال افتراضي (ليس رصدا حقيقيا): رياح م/ث، حرارة °م
    sample = {"is_night": 1, "spread": 0.8, "wind": 4, "low_cloud": 80,
              "inversion": 0, "onshore": 1, "td_minus_surface": 0.5,
              "upslope_wind": 0, "rh": 95}
    for name, r in score_fog(sample).items():
        print(f"\n{name}: {r['score']}/100")
        for t in r["support"]:
            print("  داعم:", t)
        for t in r["inhibit"]:
            print("  مثبط:", t)
        if r["missing"]:
            print("  بيانات ناقصة:", r["missing"])
