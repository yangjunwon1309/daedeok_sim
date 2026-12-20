# 대덕대교 차로 통제 시뮬레이션 (SUMO + 타슈)

유성구·서구 일부를 대상으로, 트램 공사에 따른 대덕대교 차로 통제(연구단지 방면 5→3, 둔산 방면 5→2)가
차량과 타슈 흐름에 미치는 영향을 SUMO 미시 시뮬레이션으로 계산한다. 결과는 웹 3D 지도(deck.gl)에서 재생한다.

## 구조

```
configs/
  region_daedeok.yaml        실제 연구 지역 (OSM 도로망) — bbox는 근사값, 지도에서 확인 필요
  region_schematic.yaml      시험용 스키매틱 망 (근사 배치, 보정 금지)
  holidays_kr.yaml           공휴일 (평일 수요 모델에서 제외) — 공식 달력으로 검증 필요
  scenarios/*.yaml           시나리오: 날짜, 시간대, 공사, 수요, 타슈, 전환율, 출력
sim/
  config.py                  설정 스키마 (dataclass) + YAML 로더, 알 수 없는 키는 오류
  geo.py                     거리·방위각
  io/tashu.py                타슈 대여이력 로더 (X/Y 좌표 뒤바뀜 자동 판별, 품질 플래그)
  io/traffic_counts.py       링크 교통량 로더 → routeSampler 입력
  network/build_osm.py       OSM → SUMO (교량명 등 OSM 태그를 엣지 param으로 보존)
  network/build_schematic.py 시험용 망
  network/closures.py        공사 엣지 선택 → 막을 차로 결정 → 적용(runtime/static) → GeoJSON
  network/link_mapping.py    SUMO 엣지 ↔ 표준노드링크 기하 매칭
  demand/tashu_model.py      대여 강도: 원형 시간축 local linear 회귀 + 구 단위 축소추정, 목적지 Dirichlet 모델
  demand/relocation.py       자전거번호로 과거 재배치 추정, 대여소 재고 복원, 품절 구간(검열) 탐지
  demand/car_demand.py       차량 통행표, routeSampler, 자동차→타슈 전환
  engine/runner.py           한 시나리오 × 한 시드 실행 (libsumo 루프)
  engine/tashu_ops.py        대여·반납·품절 우회·거치대 초과
  engine/rebalancing.py      재배치 트럭 (A 없음 / B 탐욕 / C OR-Tools 자리만 있음)
  output/edgedata.py         SUMO 출력 파싱, 궤적 테이블
  output/kpi.py              회랑 속도(길이가중 조화평균) 등 지표
scripts/
  run_scenario.py            시나리오 실행 (--seeds, --jobs 로 병렬)
  compare.py                 시드 평균 비교표 + 회랑 속도 그림
  export_web.py              뷰어용 data.json 생성
  build_network.py           도로망만 빌드
  prepare_counts_demand.py   교통량 → routeSampler 경로
  tashu_report.py            실제 타슈 파일 점검 (품질 플래그, 재배치 추정)
  make_synthetic_tashu.py    시험용 합성 타슈 데이터 (실제 파일과 같은 스키마)
viewer/index.html            웹 뷰어 템플릿 (MapLibre 없이 deck.gl 단독; 범용 UI에선 MapLibreOverlay로 교체)
tests/                       pytest
```

## 빠른 실행 (시험용 스키매틱 망)

```bash
bash scripts/find_tools.sh && pixi install && bash scripts/find_tools.sh   # 환경 (DEV_SPEC §2)
# 이후 python 명령은 모두 pixi run python ... 으로 실행
python scripts/make_synthetic_tashu.py
python -m pytest -q tests
python scripts/run_scenario.py configs/scenarios/schematic_baseline.yaml configs/scenarios/schematic_closure.yaml \
       configs/scenarios/schematic_closure_shift5.yaml --seeds 1 2 3 --jobs 2
python scripts/compare.py schematic_baseline schematic_closure schematic_closure_shift5
python scripts/export_web.py schematic_baseline schematic_closure schematic_closure_shift5
cd runs/report/web && python -m http.server   # 브라우저에서 열기
```

## 실제 데이터로 돌리기

1. OSM 추출본을 `data/raw/osm/`에 둔다 (대한민국 .osm.pbf + `osmium`, 또는 bbox를 잘라낸 .osm).
   `python scripts/build_network.py configs/region_daedeok.yaml`
2. 타슈 대여이력을 `data/raw/tashu/*.csv`에 두고 `python scripts/tashu_report.py "data/raw/tashu/*.csv" --region configs/region_daedeok.yaml`.
3. 표준노드링크를 WKT 표로 변환해 `link_mapping.match()`로 대응표를 만들고 검토한다.
4. 교통량을 `SCHEMA.md`의 형식으로 맞춰 `scripts/prepare_counts_demand.py`로 `fitted.rou.xml`을 만든다.
5. `configs/scenarios/daedeok_baseline.yaml`, `daedeok_closure.yaml`을 실행한다.
6. 통제 전 자료로만 보정하고, 통제 후 대덕대교 북행 퇴근길 시속 10.3km(48% 감소)를 재현하는지로 검증한다.

## 알려진 한계

- 공사 적용 `runtime` 모드는 차로를 막기만 하고 신호·연결은 그대로 둔다. 혼잡 시 합류 실패 차량이 순간이동(teleport)할 수 있다.
- `static` 모드는 막힌 차로 주변 교차로의 연결과 신호를 netconvert가 다시 추정하므로, 신호 현시를 현장 값으로 다시 넣지 않으면 통제 효과와 신호 변화가 섞인다.
- 재배치 트럭은 정차 중 가장 오른쪽 차량 차로를 2분간 막는다 (실제 이중주차와 비슷하지만 위치는 보정되지 않음).
- 전략 C(OR-Tools)는 아직 구현하지 않았고, 선택하면 오류를 낸다.
- 재고 복원은 이력에 나타난 자전거만 센다 (정비 중·창고 자전거는 보이지 않음).
