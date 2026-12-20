#!/usr/bin/env bash
# 노트북에 이미 설치된 pixi·도구·원본 데이터 위치를 찾아 configs/machine.yaml 에 기록한다.
# pixi 환경 없이 시스템 bash 로 실행해도 된다:  bash scripts/find_tools.sh
# 코드와 스크립트는 경로를 추측하지 말고 machine.yaml 의 값을 읽는다. (machine.yaml 은 커밋하지 않음)
set -u
cd "$(dirname "$0")/.." || exit 1
ROOT="$PWD"
OUT="configs/machine.yaml"

first() { for p in "$@"; do [ -n "$p" ] && [ -x "$p" ] && { echo "$p"; return; }; done; echo ""; }

# 1) pixi 실행 파일: PATH -> 기본 설치 위치 -> 홈 아래 탐색
PIXI="$(first "$(command -v pixi 2>/dev/null)" "$HOME/.pixi/bin/pixi" "$HOME/.local/bin/pixi" /usr/local/bin/pixi)"
if [ -z "$PIXI" ]; then
  PIXI="$(find "$HOME" -maxdepth 5 -type f -name pixi -perm -u+x 2>/dev/null | grep -v '/envs/' | head -1)"
fi

# 2) 다른 pixi 프로젝트 (참고용)
OTHERS="$(find "$HOME" -maxdepth 4 -name pixi.toml -not -path '*/.pixi/*' -not -path "$ROOT/*" 2>/dev/null | head -10)"

# 3) 이 프로젝트의 pixi 환경 안 도구
ENV="$ROOT/.pixi/envs/default"
PY="$(first "$ENV/bin/python")"
tool() { first "$ENV/bin/$1" "$(command -v "$1" 2>/dev/null)"; }
SUMO_BIN="$(tool sumo)"; NETCONVERT="$(tool netconvert)"; OSMIUM="$(tool osmium)"; OGR2OGR="$(tool ogr2ogr)"
SUMO_HOME_V=""
[ -n "$PY" ] && SUMO_HOME_V="$("$PY" -c 'import sumo; print(sumo.SUMO_HOME)' 2>/dev/null)"

# 4) 원본 데이터 폴더: 표준노드링크 zip 이 있는 곳
RAW=""
for d in "$ROOT/traffic_sim" "$HOME/Downloads/traffic_sim" "$HOME/traffic_sim"; do
  ls "$d"/*NODELINKDATA*.zip >/dev/null 2>&1 && { RAW="$d"; break; }
done
if [ -z "$RAW" ]; then
  RAW="$(find "$HOME" -maxdepth 4 -name '*NODELINKDATA*.zip' 2>/dev/null | head -1 | xargs -r -d '\n' dirname)"
fi

# 5) 사양
CORES="$(nproc 2>/dev/null || echo 1)"
MEM_GB="$(awk '/MemTotal/ {printf "%.1f", $2/1048576}' /proc/meminfo)"
AVAIL_GB="$(awk '/MemAvailable/ {printf "%.1f", $2/1048576}' /proc/meminfo)"
DISK_GB="$(df -BG --output=avail "$ROOT" | tail -1 | tr -dc '0-9')"
JOBS=$(( CORES > 1 ? CORES - 1 : 1 ))

q() { printf '"%s"' "$1"; }
cat > "$OUT" <<EOF
# scripts/find_tools.sh 가 $(date '+%Y-%m-%d %H:%M') 에 만든 파일. 커밋하지 않는다.
tools:
  pixi: $(q "$PIXI")
  python: $(q "$PY")
  sumo: $(q "$SUMO_BIN")
  netconvert: $(q "$NETCONVERT")
  osmium: $(q "$OSMIUM")
  ogr2ogr: $(q "$OGR2OGR")
  sumo_home: $(q "$SUMO_HOME_V")
paths:
  repo: $(q "$ROOT")
  raw_source_dir: $(q "$RAW")
machine:
  cores: $CORES
  mem_total_gb: $MEM_GB
  mem_available_gb: $AVAIL_GB
  disk_free_gb: ${DISK_GB:-0}
  default_jobs: $JOBS        # M0 첫 실행의 시드당 메모리로 다시 줄일 수 있음
  seed_peak_mem_gb: null     # M0 에서 측정해 채움
  seed_wall_s: null          # M0 에서 측정해 채움
EOF

echo "== $OUT"; cat "$OUT"
[ -n "$OTHERS" ] && { echo; echo "== 다른 pixi 프로젝트"; echo "$OTHERS"; }
echo
[ -z "$PIXI" ] && echo "[!] pixi 를 찾지 못했습니다. 설치: curl -fsSL https://pixi.sh/install.sh | bash"
[ -n "$PIXI" ] && [ -z "$PY" ] && echo "[!] 이 프로젝트 환경이 아직 없습니다: \"$PIXI\" install  을 실행한 뒤 다시 실행하세요"
[ -z "$RAW" ] && echo "[!] 원본 데이터 폴더(NODELINKDATA zip 위치)를 찾지 못했습니다"
[ -n "${DISK_GB:-}" ] && [ "${DISK_GB:-0}" -lt 20 ] && echo "[!] 디스크 여유 ${DISK_GB}GB: 20GB 미만입니다"
exit 0
