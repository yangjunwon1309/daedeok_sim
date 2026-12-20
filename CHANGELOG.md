# Changelog

## 2026-12-20 — M0 노트북 준비와 원본 점검

- `configs/machine.yaml` 기반 로더를 추가하고 SUMO, netconvert, osmium 실행 경로와 저장소 기준 경로를 사용하도록 연결했다.
- `scripts/link_raw.sh`가 원본 24개를 `data/raw/`에 심볼릭 링크했다. 원본 파일은 변경하지 않았다.
- `scripts/inventory_raw.py`가 SHA-256, 압축 멤버, 인코딩, 컬럼, 행 수, 기간, 집계 단위를 `data/raw/MANIFEST.csv`와 `runs/report/raw_inventory.md`에 기록했다. 압축은 `data/interim/`에 해제했다.
- 실제 자료 점검: VDS 20일분 1,814,400행·5분 단위, 고유 링크 ID 315개 중 표준노드링크와 정확히 일치한 ID 250개(79.4%). DW는 HTML 표 12개월·도로명 47개이며, 속도만 있고 목표 도로 8개 중 4개가 포함됐다. 타슈는 8,008,537건, 2025-12-01~2026-10-31이며 2026년 11월 파일이 없다.
- 검증: `pixi run test` — 6 passed. `pixi run schematic` — baseline/closure 모두 완료(시드 1); 실행시간 최대 16.4초, 전체 명령 최대 RSS 569,064 KiB(0.543 GiB). 이 측정값을 `configs/machine.yaml`에 기록했다.
- 병렬 기본값: `min(31코어 기준, 20.5 GiB 가용 메모리 / 0.543 GiB/시드)` 계산 결과 31을 유지한다.
- 스키매틱 실행 중 `pj_obj_create: Cannot find proj.db` 경고가 출력됐지만 종료 코드는 0이고 시나리오 출력은 생성됐다. M1 OSM 변환에서 좌표 변환이 정상인지 확인할 항목으로 남긴다.

M0 완료 조건은 충족했다. M1은 시작하지 않았다.
