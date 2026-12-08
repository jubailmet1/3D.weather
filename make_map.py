"""يبني site/index.html: تضاريس GFS ثلاثية الأبعاد مع درجات الضباب."""
import json
from pathlib import Path
import requests
import eccodes as ec
from plotly.offline import get_plotlyjs
from download import CITIES, URL, latest_cycle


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


PAGE = """<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>خريطة الضباب 3D</title>
<script>__PLOTLY__</script>
<style>body{margin:0;padding:10px;font-family:sans-serif;background:#0f1720;color:#eee}
#map{height:60vh;direction:ltr}
#zoom{position:absolute;left:4px;top:4px;z-index:5;display:flex;flex-direction:column;gap:8px}
#zoom button{width:46px;height:46px;font-size:26px;border:0;border-radius:8px;background:#fffd;color:#111}input,select{width:100%;margin:6px 0;font-size:16px}</style>
</head><body>
<h3>خريطة الضباب 3D (تجريبية)</h3>
<div id="err" style="color:#ff8080"></div>
<script>window.onerror=m=>{document.getElementById("err").textContent="خطأ: "+m}</script>
<div id="time"></div><input id="slider" type="range" min="0" value="0">
<div style="position:relative"><div id="map"></div>
<div id="zoom"><button onclick="zoom(0.8)">+</button><button onclick="zoom(1.25)">−</button><button onclick="zoom(0)">⟲</button></div></div><select id="city"></select><div id="info"></div>
<p><small>المصدر: NOAA GFS. الدرجة ليست احتمالا، ولا تستخدم لقرارات السلامة.</small></p>
<script>
const T=__TERRAIN__, R=__RESULTS__, C=__CITIES__;
const times=[...new Set(R.map(r=>r.valid_utc))], names=Object.keys(C), $=id=>document.getElementById(id);
$("slider").max=times.length-1;
names.forEach(n=>$("city").add(new Option(n,n)));
function height(n){const near=(a,v)=>a.reduce((b,x,i)=>Math.abs(x-v)<Math.abs(a[b]-v)?i:b,0);
  return T.z[near(T.y,C[n][0])][near(T.x,C[n][1])];}
const best=r=>Math.max(...Object.values(r.fog).map(f=>f.score));
function draw(){
  const t=times[$("slider").value], rows=R.filter(r=>r.valid_utc===t);
  $("time").textContent=new Date(t).toLocaleString("ar-SA-u-ca-gregory",{timeZone:"Asia/Riyadh",dateStyle:"full",timeStyle:"short"})+" (توقيت السعودية)";
  const ground={type:"surface",x:T.x,y:T.y,z:T.z,surfacecolor:T.color,cmin:-1500,cmax:9000,showscale:false,hoverinfo:"x+y+z",
    colorscale:[[0,"#1d5f99"],[0.13,"#1d5f99"],[0.14,"#4f8f4a"],[0.3,"#c9b26b"],[0.6,"#8c5a32"],[1,"#f2f2f2"]]};
  const points={type:"scatter3d",mode:"markers+text",x:rows.map(r=>C[r.city][1]),y:rows.map(r=>C[r.city][0]),
    z:rows.map(r=>height(r.city)+500),text:rows.map(r=>r.city+" "+best(r)),textposition:"top center",textfont:{color:"#fff"},
    marker:{size:8,color:rows.map(best),cmin:0,cmax:100,colorscale:[[0,"#aaa"],[0.5,"#ffb000"],[1,"#e0218a"]]}};
  const ft=[0,2500,5000,10000], labels=["السطح","≈925mb / 2500ft","≈850mb / 5000ft","≈700mb / 10000ft"];
  const r=rows.find(r=>r.city===$("city").value);
  $("info").innerHTML=Object.entries(r.fog).map(([k,f])=>"<h4>"+k+": "+f.score+"/100</h4>"+
    f.support.map(s=>"<div>✅ <bdi>"+s+"</bdi></div>").join("")+f.inhibit.map(s=>"<div>❌ <bdi>"+s+"</bdi></div>").join("")).join("");
  Plotly.react("map",[ground,points],{margin:{l:0,r:0,t:0,b:0},paper_bgcolor:"#0f1720",font:{color:"#eee"},showlegend:false,uirevision:1,
    scene:{xaxis:{title:{text:"الطول"}},yaxis:{title:{text:"العرض"}},zaxis:{title:{text:"الارتفاع"},range:[0,13000],tickvals:ft,ticktext:labels},
    aspectmode:"manual",aspectratio:{x:1.2,y:1,z:0.35},camera:{eye:{x:0,y:-1.4,z:1.1}}}},{responsive:true,displayModeBar:false});
}
const HOME={x:0,y:-1.4,z:1.1};
function zoom(k){const cam=$("map")._fullLayout.scene._scene.getCamera(), e=cam.eye, c=cam.center;
  if(!k){Plotly.relayout("map",{"scene.camera":{eye:{...HOME},center:{x:0,y:0,z:0},up:{x:0,y:0,z:1}}});return;}
  const d=Math.hypot(e.x-c.x,e.y-c.y,e.z-c.z), f=Math.min(Math.max(d*k,0.3),4)/d;
  Plotly.relayout("map",{"scene.camera":{...cam,eye:{x:c.x+(e.x-c.x)*f,y:c.y+(e.y-c.y)*f,z:c.z+(e.z-c.z)*f}}});}
$("slider").oninput=$("city").onchange=draw;
draw();
</script></body></html>"""


def main():
    results = json.loads(Path("results.json").read_text(encoding="utf-8"))
    html = PAGE
    for key, data in (("__TERRAIN__", terrain()), ("__RESULTS__", results),
                      ("__CITIES__", CITIES)):
        html = html.replace(key, json.dumps(data, ensure_ascii=False))
    html = html.replace("__PLOTLY__", get_plotlyjs())
    Path("site").mkdir(exist_ok=True)
    Path("site/index.html").write_text(html, encoding="utf-8")
    print("تم إنشاء site/index.html")


if __name__ == "__main__":
    main()
