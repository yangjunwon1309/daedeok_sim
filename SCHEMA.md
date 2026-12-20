# 데이터 스키마

시간은 엔진 안에서 모두 **시나리오 날짜 자정 기준 초**(17:00 = 61200)이고, 웹으로 나가는 좌표는 모두 WGS84 경위도다.

## 입력

### 타슈 대여이력 (원본, 대전교통공사)
| 원본 컬럼 | 정규화 | 비고 |
|---|---|---|
| 자전거번호 | bike_id | 재배치 추정·재고 복원에 사용 |
| 대여일시 / 반납일시 | t_rent / t_return | `2026-01-01 5:00`처럼 시가 0으로 채워지지 않음 |
| 대여_대여소ID / 반납_대여소ID | o_id / d_id | |
| 대여_X좌표, 대여_Y좌표 | o_lat, o_lon | **X좌표가 위도, Y좌표가 경도**. 로더가 값 범위로 판별 |
| 대여_구, 대여_동 | o_gu, o_dong | 구 단위 축소추정에 사용 |
| 이용시간(분), 이용거리(km) | dur_min, dist_km | |

품질 플래그(`quality_flags`): `flag_ops_station`(관제센터·정비·창고), `flag_too_fast`(직선거리/시간 > 30 km/h),
`flag_zero`. 플래그 행은 수요 적합에서 빼고, 재고 복원에는 남긴다.

### 대여소 재고 스냅샷 (선택, 검열 보정)
`station_id, timestamp, bikes` — 0대였던 15분 구간을 수요 평균에서 제외한다. 없으면 자전거번호로 복원한 하한값을 쓴다.

### 도로 교통량 (교통데이터DW 등)
`link_id, t_begin, t_end, volume[, speed_kmh]` — link_id는 표준링크 ID. 한글 컬럼명(링크ID, 시작시간, 교통량, 속도) 자동 인식.

### 링크 대응표
`edge_id, link_id, score, edge_lanes, link_lanes, review` — score = 버퍼 내 겹침 비율 × cos(방향차). review=True는 사람이 확인.

### 시나리오 YAML (`sim/config.py`가 정본)
```yaml
scenario:
  id, region, date
  time: {begin, end, warmup_min}
  seeds: [..]
  closures:
    - id, period: [시작일, 종료일], mode: runtime|static, source
      selector: {name_regex | edges | bbox}
      lane_rules: [{label, heading_deg: [lo, hi], keep_lanes, keep_side: right|left}]
  car_demand: {mode: trips|synthetic, files, scale, rerouting_probability, rerouting_period_s}
  tashu: {model: {trips_glob, bin_min, bandwidth_min, shrink_k, day_type, train_months, season_factor,
          dest_alpha, dest_decay_m}, capacity_default, initial_stock, walk_radius_m,
          rebalancing: {strategy: A|B|C, trucks, interval_min, capacity, stop_s}}
  modal_shift: {p, max_trip_km, station_radius_m}
  output: {dir, edgedata_period_s, fcd, fcd_period_s, fcd_window, fcd_bbox}
```

## 출력 (`runs/<scenario>/seed<k>/`)
| 파일 | 스키마 |
|---|---|
| link_state.parquet | t_begin, t_end, edge_id, speed_mps, density_vpkm, entered, left, sampled_s, traveltime_s, waiting_s |
| link_state_bike.parquet | 같은 스키마, 타슈만 |
| trajectories.parquet | t_s, veh_id, lon, lat, angle, speed, type(car/tashu/truck), lane |
| tripinfo.parquet | veh_id, vtype, depart_s, arrival_s, duration_s, length_m, timeloss_s, depart_delay_s |
| tashu_events.parquet | t_s, kind(rent/return/redirect_empty/fail_empty/overflow/no_route/same_edge), bike_vid, station_id, other_station, detail |
| tashu_stock.parquet | t_s, station_id, bikes (1분 간격) |
| truck_jobs.csv | job_id, truck, t_dispatch, t_pick, t_drop, from_station, to_station, bikes, km |
| closures.geojson | 막힌 차로 LineString (closure, edge, lane, rule, width_m) |
| kpi.json | 회랑·교량 방향별 시간대 속도, 차량 통행시간·지체, 타슈 대여/실패, 트럭 |

회랑 속도: v = Σ L_e / Σ (L_e / v_e), 1분 구간별로 계산한 뒤 통행시간을 평균한다.

## 웹 데이터 (`runs/report/web/data.json`)
`edges[{id, name, lanes, path}]`, `scenarios{sid: {label, kpi, t0_min, speed{edge_id: [km/h|null 분별]}, closures, stations[{id, name, lon, lat, cap, stock[]}], trips[{type, path, ts}]}}`, `window{anim_t0, anim_t1}`.
범용 UI의 MapView 어댑터가 이 구조를 그대로 deck.gl 레이어로 넘긴다.
