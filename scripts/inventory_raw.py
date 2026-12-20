"""Inventory the real inputs without modifying source files (DEV_SPEC §6 M0)."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import shutil
import zipfile
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
import pandas as pd
import yaml

from sim.config import load_machine


MANIFEST_FIELDS = [
    "source_file", "category", "size_bytes", "sha256", "archive_members", "encoding",
    "columns", "rows", "date_min", "date_max", "aggregation_unit", "extracted_dir", "notes",
]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _decode_sample(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp949", "euc-kr", "latin-1"):
        try:
            data.decode(encoding)
            return encoding
        except UnicodeDecodeError:
            continue
    return "binary"


def _extraction_dir(path: Path, digest: str, interim: Path) -> Path:
    name = re.sub(r"[^\w.\-가-힣]+", "_", path.stem).strip("_")
    return interim / f"{name}-{digest[:8]}"


def safe_extract(path: Path, target: Path) -> tuple[list[str], str]:
    """Extract a zip into a hash-named interim directory, rejecting path traversal."""
    with zipfile.ZipFile(path) as archive:
        names = [info.filename for info in archive.infolist() if not info.is_dir()]
        marker = target / ".source_sha256"
        if marker.exists():
            if marker.read_text(encoding="ascii").strip() != sha256(path):
                raise RuntimeError(f"Interim extraction hash mismatch at {target}")
            return names, str(target)
        if target.exists() and any(target.iterdir()):
            raise FileExistsError(f"Refusing to overwrite existing interim data: {target}")
        target.mkdir(parents=True, exist_ok=True)
        root = target.resolve()
        for info in archive.infolist():
            rel = PurePosixPath(info.filename)
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError(f"Unsafe path in archive {path.name}: {info.filename}")
            out = (target / Path(*rel.parts)).resolve()
            if out != root and root not in out.parents:
                raise ValueError(f"Unsafe path in archive {path.name}: {info.filename}")
            if info.is_dir():
                out.mkdir(parents=True, exist_ok=True)
            else:
                out.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as src, out.open("wb") as dst:
                    shutil.copyfileobj(src, dst, length=4 * 1024 * 1024)
        marker.write_text(sha256(path) + "\n", encoding="ascii")
    return names, str(target)


def _open_csv(path: Path, category: str, delimiter: str | None = None):
    with path.open("rb") as probe:
        sample = probe.read(64 * 1024)
    first_line = sample.splitlines()[0] if sample else b""
    expected = ("대여일시",) if category == "tashu" else ("YMD_ID", "VDS_ID")
    encoding = None
    for candidate in ("utf-8-sig", "cp949", "euc-kr", "latin-1"):
        try:
            header = first_line.decode(candidate)
        except UnicodeDecodeError:
            continue
        if all(token in header for token in expected):
            encoding = candidate
            break
    if encoding is None:
        raise UnicodeError(f"Could not identify {category} CSV header encoding: {path}")
    if delimiter is None:
        delimiter = "|" if header.count("|") > header.count(",") else ","
    try:
        sample.decode(encoding)
        encoding_label = encoding
        errors = "strict"
    except UnicodeDecodeError:
        # Some files contain a few malformed bytes in station names/addresses. Keep the
        # CP949 schema and timestamps readable while marking the replacement in the report.
        encoding_label = f"{encoding} (invalid bytes replaced)"
        errors = "replace"
    text = path.open("r", encoding=encoding, errors=errors, newline="")
    return text, encoding_label, delimiter


def scan_csv(path: Path, category: str) -> dict:
    text, encoding, delimiter = _open_csv(path, category)
    with text:
        reader = csv.reader(text, delimiter=delimiter)
        header = [x.strip().lstrip("\ufeff") for x in next(reader, [])]
        positions = {name: i for i, name in enumerate(header)}
        count = 0
        first_time = last_time = None
        date_min = date_max = None
        detector_ids: set[str] = set()
        link_ids: set[str] = set()
        day_minutes: set[int] = set()
        for row in reader:
            if not row or not any(x.strip() for x in row):
                continue
            count += 1

            def value(name: str) -> str:
                i = positions.get(name)
                return row[i].strip() if i is not None and i < len(row) else ""

            if category == "tashu":
                rent = value("대여일시")
                if rent:
                    date_min = rent if date_min is None or rent < date_min else date_min
                    date_max = rent if date_max is None or rent > date_max else date_max
            elif category == "vds":
                ymd, hh, minute = value("YMD_ID"), value("HH_ID"), value("MN_ID")
                if ymd and hh and minute:
                    stamp = f"{ymd}{hh.zfill(2)}{minute.zfill(2)}"
                    first_time = stamp if first_time is None or stamp < first_time else first_time
                    last_time = stamp if last_time is None or stamp > last_time else last_time
                    day_minutes.add(int(hh) * 60 + int(minute))
                detector = value("VDS_ID")
                link = value("LINK_ID")
                if detector:
                    detector_ids.add(detector)
                if link:
                    link_ids.add(link)
        if category == "vds" and len(day_minutes) > 1:
            ordered = sorted(day_minutes)
            gaps = [b - a for a, b in zip(ordered, ordered[1:]) if b > a]
            interval = min(gaps) if gaps else None
        else:
            interval = None
    return {
        "encoding": encoding,
        "columns": header,
        "rows": count,
        "date_min": date_min or first_time,
        "date_max": date_max or last_time,
        "detectors": detector_ids,
        "link_ids": link_ids,
        "interval_min": interval,
        "delimiter": delimiter,
    }


def scan_dw(path: Path) -> dict:
    data = path.read_bytes()
    encoding = _decode_sample(data[:65536])
    text = data.decode(encoding)
    tables = pd.read_html(io.StringIO(text), flavor="lxml", header=None)
    header_tables = pd.read_html(io.StringIO(text), flavor="lxml")
    if not tables:
        raise ValueError(f"No HTML tables found in DW file: {path}")
    frame = tables[0]
    months: set[str] = set()
    roads: set[str] = set()
    metrics: set[str] = set()
    for row in frame.itertuples(index=False, name=None):
        if len(row) < 3:
            continue
        month, road = ("" if pd.isna(x) else str(x).strip() for x in row[:2])
        if re.fullmatch(r"\d{4}년\s*\d{1,2}월", month):
            m = re.search(r"(\d{4})년\s*(\d{1,2})월", month)
            months.add(f"{m.group(1)}-{int(m.group(2)):02d}")
            if road:
                roads.add(road)
        # HTML header cells are read as DataFrame column headers and are not records.
    # The two-row HTML header appears as a MultiIndex with (hour, measure) pairs.
    for column in header_tables[0].columns:
        if isinstance(column, tuple) and len(column) > 1:
            metrics.add(str(column[1]).strip())
    values = [str(x) for x in frame.iloc[:, 0].dropna()]
    # Rows with a parseable month carry a road name; 2026-xx months are the actual period.
    rows = sum(bool(re.fullmatch(r"\d{4}년\s*\d{1,2}월", x.strip())) for x in values)
    return {
        "encoding": encoding,
        "columns": ["월", "도로"] + [f"{hour:02d}:00" for hour in range(24)],
        "rows": rows,
        "months": sorted(months),
        "roads": sorted(roads),
        "metrics": sorted(metrics),
        "table_count": len(tables),
        "shape": frame.shape,
    }


def scan_nodelink(extracted: Path) -> dict:
    try:
        import shapefile
    except ImportError as exc:
        raise RuntimeError("pyshp is required for the node-link inventory; install via pixi.toml") from exc
    shp = next(extracted.rglob("MOCT_LINK.shp"))
    with shapefile.Reader(str(shp), encoding="cp949") as reader:
        fields = [row[0] for row in reader.fields[1:]]
        records = reader.numRecords
        link_col = next((x for x in fields if x.upper() == "LINK_ID"), None)
        link_ids = {str(rec[link_col]).strip() for rec in reader.iterRecords()} if link_col else set()
    prj = shp.with_suffix(".prj")
    prj_text = prj.read_text(encoding="ascii", errors="replace") if prj.exists() else ""
    try:
        from pyproj import CRS
        crs = CRS.from_wkt(prj_text).to_string() if prj_text else "unknown"
    except Exception:
        crs = "WKT present; CRS parse failed"
    return {"columns": fields, "rows": records, "link_ids": link_ids, "crs": crs,
            "encoding": "CP949 (DBF, no .cpg); ASCII (PRJ)"}


def _raw_files(raw: Path) -> list[tuple[Path, str]]:
    groups = [
        ("osm", raw / "osm", "*.osm.pbf"),
        ("nodelink", raw / "nodelink", "*.zip"),
        ("dw", raw / "traffic" / "dw", "*.xls"),
        ("tashu", raw / "tashu", "*.zip"),
        ("vds", raw / "traffic" / "vds", "*.zip"),
    ]
    result = [(p, category) for category, folder, glob in groups for p in sorted(folder.glob(glob))]
    expected = {"osm": 1, "nodelink": 1, "dw": 1, "tashu": 1, "vds": 20}
    counts = Counter(category for _, category in result)
    if dict(counts) != expected:
        raise FileNotFoundError(f"Raw link count mismatch: expected {expected}, found {dict(counts)}; run `bash scripts/link_raw.sh`")
    return result


def _manifest_row(path: Path, category: str, digest: str, members: list[str] | None,
                  encoding: str, columns: list[str], rows: int | str, date_min: str,
                  date_max: str, unit: str, extracted: str, notes: str = "") -> dict:
    return {
        "source_file": path.name,
        "category": category,
        "size_bytes": path.stat().st_size,
        "sha256": digest,
        "archive_members": json.dumps(members or [], ensure_ascii=False),
        "encoding": encoding,
        "columns": json.dumps(columns, ensure_ascii=False),
        "rows": rows,
        "date_min": date_min,
        "date_max": date_max,
        "aggregation_unit": unit,
        "extracted_dir": extracted,
        "notes": notes,
    }


def main() -> int:
    machine = load_machine()
    repo = machine.repo
    raw, interim = repo / "data" / "raw", repo / "data" / "interim"
    interim.mkdir(parents=True, exist_ok=True)
    files = _raw_files(raw)
    manifest: list[dict] = []
    details: dict[str, dict] = {}
    nodelink_ids: set[str] = set()

    for path, category in files:
        print(f"Inspecting {path.name}", flush=True)
        digest = sha256(path)
        if zipfile.is_zipfile(path):
            out = _extraction_dir(path, digest, interim)
            members, extracted_text = safe_extract(path, out)
            extracted = Path(extracted_text)
        else:
            members, extracted = [], None

        if category == "nodelink":
            info = scan_nodelink(extracted)
            nodelink_ids = info["link_ids"]
            row = _manifest_row(path, category, digest, members, info["encoding"], info["columns"],
                                info["rows"], "", "", "road-link GIS snapshot; no time aggregation",
                                str(extracted.relative_to(repo)), f"MOCT_LINK CRS: {info['crs']}; exact LINK_ID values counted")
            details["nodelink"] = info
        elif category == "dw":
            info = scan_dw(path)
            row = _manifest_row(path, category, digest, [], info["encoding"], info["columns"],
                                info["rows"], info["months"][0] if info["months"] else "",
                                info["months"][-1] if info["months"] else "",
                                "도로 × 월 × 정시 시작 1시간; 24개 시간대 평균 통행속도(km/h)", "",
                                f"HTML table ({info['table_count']} table(s), shape={info['shape']}); metrics={info['metrics']}; weekday-only flag unavailable")
            details["dw"] = info
        elif category == "tashu":
            monthly = []
            for member in sorted(extracted.rglob("*.csv")):
                info = scan_csv(member, "tashu")
                monthly.append({"file": member.name, **info})
            if not monthly:
                raise ValueError(f"No Tashu CSV members found in {path.name}")
            rows = sum(m["rows"] for m in monthly)
            dmin = min(m["date_min"] for m in monthly if m["date_min"])
            dmax = max(m["date_max"] for m in monthly if m["date_max"])
            cols = monthly[0]["columns"]
            encodings = sorted({m["encoding"] for m in monthly})
            row = _manifest_row(path, category, digest, members, ", ".join(encodings), cols, rows,
                                dmin, dmax, "대여 1건/행; 대여일시·반납일시 (시간 단위 원시 기록)",
                                str(extracted.relative_to(repo)), f"monthly files={len(monthly)}; monthly row counts and periods below")
            details["tashu"] = {"monthly": monthly, "columns": cols, "rows": rows, "date_min": dmin, "date_max": dmax}
        elif category == "vds":
            member_paths = [extracted / name for name in members if name.lower().endswith(".csv")]
            if not member_paths:
                raise ValueError(f"No VDS CSV member found in {path.name}")
            info = scan_csv(member_paths[0], "vds")
            date = re.search(r"\[(\d{8})\]", path.name)
            vds_date = date.group(1) if date else ""
            match_count = len(info["link_ids"] & nodelink_ids) if nodelink_ids else 0
            # Node-link archive sorts before VDS files, so the exact ID join is available here.
            match_rate = match_count / len(info["link_ids"]) if info["link_ids"] else 0.0
            row = _manifest_row(path, category, digest, members, info["encoding"], info["columns"],
                                info["rows"], vds_date, vds_date,
                                f"VDS 검지기별 {info['interval_min'] or '확인 불가'}분 집계", str(extracted.relative_to(repo)),
                                f"detectors={len(info['detectors'])}; unique LINK_ID={len(info['link_ids'])}; exact MOCT_LINK match={match_count}/{len(info['link_ids'])} ({match_rate:.1%})")
            details.setdefault("vds", {"files": [], "columns": info["columns"], "detectors": set(), "link_ids": set(), "rows": 0})
            vds_detail = details["vds"]
            vds_detail["files"].append({"date": vds_date, "rows": info["rows"], "detectors": len(info["detectors"]),
                                        "link_ids": len(info["link_ids"]), "matched": match_count,
                                        "match_rate": match_rate, "interval": info["interval_min"]})
            vds_detail["detectors"].update(info["detectors"])
            vds_detail["link_ids"].update(info["link_ids"])
            vds_detail["rows"] += info["rows"]
        elif category == "osm":
            row = _manifest_row(path, category, digest, [], "binary PBF", ["OSM node", "way", "relation", "tags"],
                                "", "2026-12-19 snapshot", "2026-12-19 snapshot", "OSM road-network snapshot; not a time series", "",
                                "PBF header/tags; tag keys are open-ended")
            details["osm"] = {"snapshot": "2026-12-19", "size_bytes": path.stat().st_size}
        else:
            raise ValueError(f"Unsupported raw category: {category}")
        manifest.append(row)

    report_dir = repo / "runs" / "report"
    report_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = raw / "MANIFEST.csv"
    with manifest_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=MANIFEST_FIELDS)
        writer.writeheader()
        writer.writerows(manifest)
    report_path = report_dir / "raw_inventory.md"
    report_path.write_text(render_report(manifest, details, repo), encoding="utf-8")
    print(f"Wrote {manifest_path}")
    print(f"Wrote {report_path}")
    print(f"Inventoried {len(manifest)} raw originals; extracted archives under {interim}")
    return 0


def render_report(manifest: list[dict], details: dict, repo: Path) -> str:
    dw = details["dw"]
    tashu = details["tashu"]
    vds = details["vds"]
    nodelink = details["nodelink"]
    total_bytes = sum(int(row["size_bytes"]) for row in manifest)
    first_vds = datetime.strptime("20220525", "%Y%m%d").date()
    expected_vds = {(first_vds + timedelta(days=i)).strftime("%Y%m%d") for i in range(22)}
    missing_dates = sorted(expected_vds - {f["date"] for f in vds["files"]})
    vds_road_ids = sorted(vds["link_ids"])
    standard_matches = len(set(vds_road_ids) & nodelink["link_ids"])
    traffic_roads = yaml.safe_load((repo / "configs" / "traffic_roads.yaml").read_text(encoding="utf-8"))["roads"]
    dw_names = set(dw["roads"])
    dw_aliases = yaml.safe_load((repo / "configs" / "traffic_roads.yaml").read_text(encoding="utf-8")).get("dw_alias", {})
    target_roads = []
    for group in ("corridor", "detour_official", "construction"):
        target_roads.extend(traffic_roads.get(group, []))
    target_roads = list(dict.fromkeys(target_roads))
    coverage_rows = []
    for name in target_roads:
        candidate = dw_aliases.get(name, name)
        covered = candidate in dw_names
        coverage_rows.append((name, candidate if candidate != name else "—", "포함" if covered else "없음"))

    manifest_table = [
        "| 원본 파일 | 분류 | 크기(MB) | SHA-256 | 인코딩 | 행/레코드 | 기간 | 집계 단위 |",
        "|---|---|---:|---|---|---:|---|---|",
    ]
    for row in manifest:
        size = int(row["size_bytes"]) / (1024 * 1024)
        digest = row["sha256"]
        digest_short = f"`{digest[:16]}…`"
        period = "—" if not row["date_min"] and not row["date_max"] else (
            row["date_min"] if row["date_min"] == row["date_max"] else f"{row['date_min']} ~ {row['date_max']}"
        )
        unit = row["aggregation_unit"].replace("|", "\\|")
        manifest_table.append(f"| `{row['source_file']}` | {row['category']} | {size:.2f} | {digest_short} | {row['encoding']} | {row['rows']} | {period} | {unit} |")

    monthly_rows = ["| 파일(월) | 행 수 | 대여일시 첫 기록 | 대여일시 마지막 기록 |", "|---|---:|---|---|"]
    for month in tashu["monthly"]:
        monthly_rows.append(f"| `{month['file']}` | {month['rows']:,} | {month['date_min']} | {month['date_max']} |")
    vds_dates = ", ".join(f["date"] for f in vds["files"])
    vds_detail_rows = ["| 날짜 | 행 수 | 검지기 수 | 고유 LINK_ID | 표준노드링크 일치 | 간격 |", "|---|---:|---:|---:|---:|---:|"]
    for f in vds["files"]:
        vds_detail_rows.append(f"| {f['date']} | {f['rows']:,} | {f['detectors']:,} | {f['link_ids']:,} | {f['matched']:,} ({f['match_rate']:.1%}) | {f['interval'] or '—'}분 |")

    covered_count = sum(row[2] == "포함" for row in coverage_rows)
    report = f"""# 원본 데이터 점검 (M0)

생성: `configs/machine.yaml`의 `paths.raw_source_dir` 원본과 `data/raw/` 링크를 기준으로 `pixi run python scripts/inventory_raw.py` 실행. 원본은 읽기만 했고, 압축은 `data/interim/`에 풀었습니다.

## 전체 목록

- 원본 파일: **{len(manifest)}개**, 합계 **{total_bytes / (1024**3):.2f} GiB**
- 파일별 SHA-256 전체 값, 압축 멤버, 컬럼 및 기타 값은 [`data/raw/MANIFEST.csv`](../../data/raw/MANIFEST.csv)에 기록했습니다.
- 압축 해제 폴더는 각 manifest 행의 `extracted_dir`에 있습니다. PBF와 HTML 워크북은 압축 형식이 아니므로 풀지 않았습니다.

{chr(10).join(manifest_table)}

## DW 월별 통계

- 형식: **HTML** (`.xls` 확장자; BIFF 아님), HTML 표 {dw['table_count']}개, 크기 {dw['shape'][0]}행 × {dw['shape'][1]}열.
- 수록 월: **{', '.join(dw['months'])}**; 도로명 {len(dw['roads'])}개.
- 지표 행은 24개 시간대 모두 **통행속도(km/h)**입니다. 별도의 교통량 열은 없습니다.
- 단위: 도로 × 월 × 정시 시작 1시간 평균. 파일에 날짜별 원자료나 평일/주말 구분이 없어 평일만 집계했는지는 확인할 수 없습니다.
- 대상 도로 포함 여부: {covered_count}/{len(coverage_rows)}개.

| 표준노드링크 도로명 | DW 별칭 | 수록 여부 |
|---|---|---|
{chr(10).join(f'| {name} | {alias} | {status} |' for name, alias, status in coverage_rows)}

## VDS 점유율 자료

- **{len(vds['files'])}개 일별 ZIP**, 수록일 {vds_dates}. 누락일: {', '.join(str(x) for x in missing_dates) or '없음'}.
- 정규화 전 컬럼: `{', '.join(vds['columns'])}`. `LINK_ID`가 있고 도로명 컬럼은 없습니다.
- 총 {vds['rows']:,}행, 전체 고유 검지기 {len(vds['detectors']):,}개, 고유 `LINK_ID` {len(vds['link_ids']):,}개.
- 시간 집계는 파일별 분 필드 간격을 확인했습니다. 아래 표에 각 파일의 검지기와 표준노드링크 `MOCT_LINK.LINK_ID` 완전 일치 건수를 남겼습니다. 전체 고유 ID 중 일치 {standard_matches:,}/{len(vds['link_ids']):,} ({standard_matches / max(1, len(vds['link_ids'])):.1%}).

{chr(10).join(vds_detail_rows)}

## 표준노드링크

- ZIP 멤버 {len(json.loads(next(row['archive_members'] for row in manifest if row['category'] == 'nodelink')))}개를 `data/interim/`에 풀었습니다. `MOCT_LINK` 레코드 {nodelink['rows']:,}개, 컬럼: `{', '.join(nodelink['columns'])}`.
- DBF는 `.cpg` 파일이 없어 CP949로 읽었습니다. `.prj` 판독 좌표계: **{nodelink['crs']}**.

## 타슈 대여 이력

- ZIP 안 월별 CSV **{len(tashu['monthly'])}개**, 합계 **{tashu['rows']:,}행**. 파일은 2025년 12월~2026년 10월분이고, 2026년 11월 CSV는 없습니다.
- 실제 대여일시 범위: **{tashu['date_min']} ~ {tashu['date_max']}**. ZIP 이름에 `20261102`가 있지만 내부 CSV는 2025-12~2026-10분만 있고 11월 파일은 없습니다.
- 원본 컬럼: `{', '.join(tashu['columns'])}`. 월별 CSV 인코딩은 UTF-8 BOM 또는 CP949이며, 일부 CP949 파일에 디코딩 대체가 필요한 비정상 바이트가 있어 manifest에 표시했습니다.

{chr(10).join(monthly_rows)}

## M0 점검 메모

- OSM PBF는 `south-korea-261219.osm.pbf` 스냅샷이며, 시간 집계 자료가 아닙니다. 파일 SHA-256과 크기는 manifest에 기록했습니다.
- VDS 자료는 2022년 5월 25일~6월 15일의 일별 ZIP 20개입니다. 평일 분석에서는 주말과 2022-06-01 지방선거일, 2022-06-06 현충일을 제외해야 합니다.
- DW 통계는 월별 도로 전체 평균이라 방향·링크·15분 분포가 없습니다. 링크별 분포는 VDS 2022에서 가져오고 2026 수준과 결합하는 값은 추정으로 표기해야 합니다.
- 타슈 자료는 2026-10-31까지이며 11월 파일 자체가 없습니다. 통제 후 실제 타슈 변화 분석은 추가 이력 없이는 할 수 없습니다.
"""
    return report


if __name__ == "__main__":
    raise SystemExit(main())
