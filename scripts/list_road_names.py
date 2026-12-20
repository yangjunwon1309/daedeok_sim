"""연구 영역(bbox) 안 표준노드링크의 도로명을 모아, DW 월별 통계의 도로명과 링크를 잇는 기준표를 만든다.

    pixi run roads "traffic_sim/[2026-12-17]NODELINKDATA.zip" \
        --region configs/region_daedeok.yaml --roads configs/traffic_roads.yaml

입력: NODELINKDATA zip (안에 zip이 또 있어도 됨) 또는 MOCT_LINK.shp 가 있는 폴더.
읽는 필드: LINK_ID, ROAD_NAME, ROAD_RANK, LANES (없으면 그 칸만 비움).
좌표계는 .prj 를 읽어 정한다. .prj 가 없으면 추측하지 않고 멈춘다.

출력: runs/net_report/road_names_in_bbox.csv (도로명별 링크 수, 영역 안 길이, 최대 차로, 도로등급, 추천 여부)
추천 규칙: (ROAD_RANK 101~103 또는 최대 차로 4 이상) 이고 영역 안 길이 >= --min-km, "번길"·"번안길"·이름 없음은 제외.
(대전은 이면도로도 대부분 104 특별·광역시도라 104 는 기준에서 뺐다.)
traffic_roads.yaml 의 필수 도로명이 표준노드링크에 없으면 비슷한 이름을 함께 보여준다.
"""
from __future__ import annotations

import argparse
import csv
import difflib
import io
import math
import tempfile
import warnings
import zipfile
from collections import defaultdict
from pathlib import Path

import shapefile  # pyshp
import yaml
from pyproj import CRS, Transformer

from sim.config import load_machine

warnings.filterwarnings("ignore", message="Specified encoding")

RANK_NAME = {"101": "고속도로", "102": "도시고속도로", "103": "일반국도", "104": "특별·광역시도",
             "105": "국가지원지방도", "106": "지방도", "107": "시군도", "108": "기타"}


def _extract_link_shp(src: Path, workdir: Path) -> Path:
    """Return the path of MOCT_LINK.shp, extracting it (and its sidecars) from nested zips if needed."""
    if src.is_dir():
        hits = sorted(src.rglob("MOCT_LINK.shp"))
        if not hits:
            raise SystemExit(f"{src}: MOCT_LINK.shp 를 찾지 못했습니다")
        return hits[0]

    def walk(zf: zipfile.ZipFile) -> Path | None:
        names = zf.namelist()
        shp = [n for n in names if n.upper().endswith("MOCT_LINK.SHP")]
        if shp:
            stem = shp[0][:-4]
            for n in names:
                if n[:-4] == stem and n[-4:].lower() in (".shp", ".shx", ".dbf", ".prj", ".cpg"):
                    out = workdir / ("MOCT_LINK" + n[-4:].lower())
                    out.write_bytes(zf.read(n))
            return workdir / "MOCT_LINK.shp"
        for n in names:
            if n.lower().endswith(".zip"):
                got = walk(zipfile.ZipFile(io.BytesIO(zf.read(n))))
                if got:
                    return got
        return None

    got = walk(zipfile.ZipFile(src))
    if not got:
        raise SystemExit(f"{src}: 압축 안에 MOCT_LINK.shp 가 없습니다")
    return got


def _encoding(shp: Path) -> str:
    cpg = shp.with_suffix(".cpg")
    if cpg.exists():
        enc = cpg.read_text(errors="ignore").strip()
        if enc:
            return "cp949" if enc.upper() in ("EUC-KR", "EUCKR", "949", "CP949") else enc
    return "cp949"


def _length_m(pts: list[tuple[float, float]], projected: bool) -> float:
    total = 0.0
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if projected:
            total += math.hypot(x1 - x0, y1 - y0)
        else:  # lon/lat: equirectangular is enough for short segments
            k = math.cos(math.radians((y0 + y1) / 2))
            total += 111320 * math.hypot((x1 - x0) * k, y1 - y0)
    return total


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("nodelink", help="NODELINKDATA zip 또는 압축을 푼 폴더")
    ap.add_argument("--region", default="configs/region_daedeok.yaml")
    ap.add_argument("--roads", default="configs/traffic_roads.yaml")
    ap.add_argument("--min-km", type=float, default=1.0)
    ap.add_argument("--out", default="runs/net_report/road_names_in_bbox.csv")
    a = ap.parse_args()
    root = load_machine().repo
    resolve = lambda p: Path(p).expanduser() if Path(p).expanduser().is_absolute() else root / p

    bb = yaml.safe_load(resolve(a.region).read_text(encoding="utf-8"))["region"]["bbox"]
    w, s, e, n = bb["west"], bb["south"], bb["east"], bb["north"]
    roads_path = resolve(a.roads)
    roads_cfg = yaml.safe_load(roads_path.read_text(encoding="utf-8"))["roads"] if roads_path.exists() else {}
    required = [r for k in ("corridor", "detour_official", "construction") for r in roads_cfg.get(k, []) or []]
    expected = [r for k in ("connector", "connector_expected", "expressway") for r in roads_cfg.get(k, []) or []]

    with tempfile.TemporaryDirectory() as tmp:
        shp = _extract_link_shp(resolve(a.nodelink), Path(tmp))
        prj = shp.with_suffix(".prj")
        if not prj.exists():
            raise SystemExit(f"{shp}: .prj 가 없어 좌표계를 정할 수 없습니다 (추측하지 않음)")
        crs = CRS.from_wkt(prj.read_text(errors="ignore"))
        to_wgs = Transformer.from_crs(crs, 4326, always_xy=True)
        projected = crs.is_projected
        r = shapefile.Reader(str(shp), encoding=_encoding(shp), encodingErrors="replace")
        fields = [f[0] for f in r.fields[1:]]
        idx = {k: fields.index(k) for k in ("LINK_ID", "ROAD_NAME", "ROAD_RANK", "LANES") if k in fields}
        if "ROAD_NAME" not in idx:
            raise SystemExit(f"ROAD_NAME 필드가 없습니다. 필드: {fields}")

        agg = defaultdict(lambda: {"links": 0, "m_in": 0.0, "lanes": 0, "ranks": set()})
        for sr in r.iterShapeRecords():
            pts = sr.shape.points
            if len(pts) < 2:
                continue
            lon, lat = to_wgs.transform([p[0] for p in pts], [p[1] for p in pts])
            inside = [w <= x <= e and s <= y <= n for x, y in zip(lon, lat)]
            if not any(inside):
                continue
            rec = sr.record
            name = str(rec[idx["ROAD_NAME"]] or "").strip() or "(이름 없음)"
            seg = [p for p, ok in zip(pts, inside) if ok]
            frac = len(seg) / len(pts)
            g = agg[name]
            g["links"] += 1
            g["m_in"] += _length_m(pts, projected) * frac
            if "LANES" in idx:
                try:
                    g["lanes"] = max(g["lanes"], int(float(rec[idx["LANES"]] or 0)))
                except ValueError:
                    pass
            if "ROAD_RANK" in idx:
                g["ranks"].add(str(rec[idx["ROAD_RANK"]]).strip())

    rows = []
    for name, g in agg.items():
        major = bool(g["ranks"] & {"101", "102", "103"}) or g["lanes"] >= 4
        minor_name = name in ("(이름 없음)", "-") or "번길" in name or "번안길" in name
        km = g["m_in"] / 1000
        rows.append({"road_name": name, "links": g["links"], "km_in_bbox": round(km, 2), "max_lanes": g["lanes"],
                     "road_rank": ",".join(sorted(RANK_NAME.get(x, x) for x in g["ranks"])),
                     "recommend": major and km >= a.min_km and not minor_name,
                     "role": ("필수" if name in required else "연결" if name in expected else "")})
    rows.sort(key=lambda x: (-int(x["role"] == "필수"), -int(x["recommend"]), -x["km_in_bbox"]))

    out = resolve(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        wr = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ["road_name"])
        wr.writeheader()
        wr.writerows(rows)

    names = [x["road_name"] for x in rows]
    print(f"영역 {w},{s} ~ {e},{n} | 좌표계 {crs.name} | 도로명 {len(rows)}개 -> {out}\n")
    print(f"{'도로명':<14}{'링크':>6}{'km':>8}{'차로':>5}  등급 / 구분")
    for x in rows:
        if x["role"] or x["recommend"]:
            mark = "*" if x["recommend"] else " "
            print(f"{mark}{x['road_name']:<13}{x['links']:>6}{x['km_in_bbox']:>8}{x['max_lanes']:>5}  {x['road_rank']} {x['role']}")
    missing = [r for r in required + expected if r not in names]
    for m in missing:
        near = difflib.get_close_matches(m, names, n=3, cutoff=0.4)
        print(f"\n[없음] {m}: 영역 안 표준노드링크에 이 이름이 없습니다. 비슷한 이름: {near or '없음'}")
    picks = [x["road_name"] for x in rows if x["recommend"] or x["role"] == "필수"]
    print("\n보정 대상 도로(추천+필수):", ", ".join(picks))


if __name__ == "__main__":
    main()
