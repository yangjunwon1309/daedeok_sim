# AGENTS.md

이 저장소는 대덕대교 차로 통제 교통 시뮬레이션(SUMO + 타슈)이다. 작업 전에 `DEV_SPEC.md`(작업 지시와 결정 사항),
`README.md`(구조), `SCHEMA.md`(입출력 형식)를 읽는다.

## 환경
pixi만 쓴다 (apt·pip·venv 금지, 사용자 노트북에 python3-venv·pip 없음). 도구·데이터 경로는 `configs/machine.yaml`에서 읽는다.
```bash
bash scripts/find_tools.sh             # pixi·도구·원본 폴더 탐색 -> configs/machine.yaml
pixi install                           # PATH에 없으면 machine.yaml 의 tools.pixi 경로로 실행
bash scripts/find_tools.sh             # 환경 안 sumo·osmium·SUMO_HOME 기록
pixi run python scripts/make_synthetic_tashu.py
```

## 반드시 통과해야 하는 것
```bash
pixi run test
pixi run schematic
```

## 규칙
- 원본은 `machine.yaml`의 `raw_source_dir`(지금 `~/daedeok_sim/traffic_sim/`)에 있고 `data/raw/`는 그 심볼릭 링크다. 원본을 수정·이동·커밋하지 않는다. 압축 해제는 `data/interim/`에 한다.
- 지역·날짜·도로명은 YAML에만 둔다.
- 새 원본 형식은 `sim/io/adapters/`의 어댑터로 정규화 스키마에 맞춘다. 원본 컬럼은 파일을 직접 열어 확인한다.
- 설정 dataclass(`sim/config.py`)에 필드를 추가하면 기본값을 주어 기존 YAML이 그대로 읽히게 한다.
- 결과 보고는 시드 평균과 범위로 한다. 가정(전환율 등)과 측정값을 구분한다.
- 현장 메모(`configs/site_notes/*.md`)를 공사 YAML로 옮길 때 모호한 해석은 YAML 주석과 보고서에 남긴다.
