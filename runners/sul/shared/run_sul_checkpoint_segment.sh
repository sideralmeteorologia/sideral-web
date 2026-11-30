#!/usr/bin/env bash
set -euo pipefail

START_HOUR="$1"
END_HOUR="$2"
SEGMENT_INDEX="$3"
COLD_START="$4"
SEGMENT_STARTED_AT="$(date +%s)"

: "$GH_TOKEN"
: "$CHECKPOINT_TAG"
: "$GITHUB_REPOSITORY"

ROOT="$GITHUB_WORKSPACE"
INPUT="$ROOT/sul_restart_input"
mkdir -p "$INPUT"

(( START_HOUR >= 0 && END_HOUR > START_HOUR && END_HOUR <= 48 )) || {
  echo "F000-F048 SUL: intervalo invalido" >&2
  exit 1
}
case "$COLD_START" in 0|1) ;; *) echo "COLD_START deve ser 1 no F000" >&2; exit 1 ;; esac

source "$ROOT/runners/sul/shared/ensure_eccodes_tools.sh"
for tool in grib_set grib_copy grib_count; do
  command -v "$tool" >/dev/null || { echo "ecCodes/$tool indisponivel" >&2; exit 10; }
done

chmod +x runners/sul/shared/run_sul_checkpoint_segment.sh runners/sul/icon/run_sul_icon_wrf.sh runners/sul/shared/run_sul_wrf_with_source.sh runners/sul/shared/run_sul_restart_segment.sh

export SOURCE_MODEL="${SOURCE_MODEL:-icon}"
export MODEL_VARIANT="${MODEL_VARIANT:-wrf}"
export WRF2_TOMORROW="${WRF2_TOMORROW:-0}"
[[ "$SOURCE_MODEL" == "icon" ]] || { echo "SUL aceita somente ICON como fonte atmosférica" >&2; exit 2; }
[[ "$MODEL_VARIANT" =~ ^(wrf|wrf2)$ ]] || { echo "MODEL_VARIANT inválida: $MODEL_VARIANT" >&2; exit 2; }
[[ "$WRF2_TOMORROW" =~ ^[01]$ ]] || { echo "WRF2_TOMORROW inválida" >&2; exit 2; }
[[ "$MODEL_VARIANT" == "wrf2" || "$WRF2_TOMORROW" == "0" ]] || { echo "WRF1 não pode deslocar o ciclo para amanhã" >&2; exit 2; }
export WRF_TARGET_RESOLUTION_KM="${WRF_TARGET_RESOLUTION_KM:-4}"
export WRF_DX_METERS="${WRF_DX_METERS:-4000}" WRF_DY_METERS="${WRF_DY_METERS:-4000}"
export WRF_E_WE="${WRF_E_WE:-271}" WRF_E_SN="${WRF_E_SN:-335}"
export WRF_HISTORY_INTERVAL_MINUTES="${WRF_HISTORY_INTERVAL_MINUTES:-60}"
export WRF_TIME_STEP="${WRF_TIME_STEP:-24}"
export WRF_MPI_PROCS="${WRF_MPI_PROCS:-4}"
BOUNDARY_GROUP_END=$(( ((START_HOUR / 3) + 1) * 3 ))
(( BOUNDARY_GROUP_END > 48 )) && BOUNDARY_GROUP_END=48
export WRF_BOUNDARY_END_HOUR="$BOUNDARY_GROUP_END"
export WRF_REF_LAT=-28.0 WRF_REF_LON=-53.5 WRF_STAND_LON=-53.5
export WRF_RUN_HOURS=$((END_HOUR-START_HOUR))
export WRF_START_HOUR="$START_HOUR" WRF_END_HOUR="$END_HOUR"


prepare_source() {
  local boundary_only="${1:?Informe 0 para cold start, 1 para LBC de restart}"
  local model="${SOURCE_MODEL:-icon}"
  local runner rc

  case "$model" in
    icon) runner="runners/sul/icon/run_sul_icon_wrf.sh" ;;
    *) echo "SOURCE_MODEL inválido no piloto SUL: $model (somente ICON)" >&2; return 2 ;;
  esac

  export WRF_BOUNDARY_ONLY="$boundary_only"
  echo "===== SIDERAL/SUL SOURCE FIXED: ${model^^}; boundary_only=$boundary_only ====="
  if bash "$runner"; then
    rc=0
  else
    rc=$?
    echo "ERRO: fonte exclusiva ${model^^} falhou (exit=$rc); nenhuma fonte alternativa será tentada." >&2
    return "$rc"
  fi

  SOURCE_MODEL="$model"
  printf 'RUN_DATE=%s\nRUN_CYCLE=%s\nSOURCE_MODEL=%s\nMODEL_VARIANT=%s\nWRF2_TOMORROW=%s\n' "$RUN_DATE" "$RUN_CYCLE" "$SOURCE_MODEL" "$MODEL_VARIANT" "$WRF2_TOMORROW" > sul-run.env
 : # checkpoint handled by GitHub Actions artifact
}

if [[ "$COLD_START" == "0" ]]; then
  rm -rf "$INPUT/normalized"
 : # checkpoint handled by GitHub Actions artifact
  source "$INPUT/sul-run.env"
  export RUN_DATE RUN_CYCLE SOURCE_MODEL
 : # checkpoint handled by GitHub Actions artifact
 : # checkpoint handled by GitHub Actions artifact
  mkdir -p "$INPUT/normalized"
  for f in "$INPUT"/sul-restart-"$START_HOUR"-*; do
    [[ -f "$f" ]] || continue
    cp -f "$f" "$INPUT/normalized/$(basename "$f" | sed -E "s/^sul-restart-$START_HOUR-//; s/_([0-9]{2})[.]([0-9]{2})[.]([0-9]{2})$/_\1:\2:\3/")"
  done
  cp -f "$INPUT/sul-namelist.input" "$INPUT/normalized/namelist.input"
  test -s "$INPUT/sul-boundary-4km-wrfbdy_d01" || { echo "Boundary SUL ausente no checkpoint" >&2; exit 24; }
  cp -f "$INPUT/sul-boundary-4km-wrfbdy_d01" "$INPUT/normalized/wrfbdy_d01"
  cp -f "$INPUT/sul-run.env" "$ROOT/sul-run.env"

  if (( START_HOUR % 3 == 0 )); then
    export FORCE_RUN_DATE="$RUN_DATE" FORCE_RUN_CYCLE="$RUN_CYCLE"
    export WRF_TARGET_RESOLUTION_KM=4 WRF_DX_METERS=4000 WRF_DY_METERS=4000
    export WRF_E_WE=271 WRF_E_SN=335
    export WRF_HISTORY_INTERVAL_MINUTES=60 WRF_TIME_STEP=24 WRF_MPI_PROCS=4
    export WRF_START_HOUR="$START_HOUR" WRF_END_HOUR="$END_HOUR"
    export WRF_BOUNDARY_END_HOUR="$BOUNDARY_GROUP_END" WRF_BOUNDARY_ONLY=1
    echo "SUL: preparando LBC do grupo F$START_HOUR-F$BOUNDARY_GROUP_END"
    BOUNDARY_PREP_STARTED_AT="$(date +%s)"
    prepare_source 1
    echo "SUL_METRIC boundary_prepare_seconds=$(( $(date +%s) - BOUNDARY_PREP_STARTED_AT ))"
    test -s "$ROOT/wrf_work/run/wrfbdy_d01" || { echo "LBC SUL ausente para F$START_HOUR-F$BOUNDARY_GROUP_END" >&2; exit 27; }
    test -s "$ROOT/wrf_work/run/wrfinput_d01" || { echo "ERRO: wrfinput ausente"; exit 28; }
    cp -f "$ROOT/wrf_work/run/wrfbdy_d01" "$INPUT/normalized/wrfbdy_d01"
  else
    test -s "$INPUT/normalized/wrfbdy_d01" || { echo "LBC SUL ausente para F$START_HOUR-F$END_HOUR" >&2; exit 27; }
    echo "SUL: reutilizando LBC do checkpoint anterior"
  fi
  test -s "$INPUT/normalized/wrfbdy_d01"
  test -s "$INPUT/normalized/namelist.input"
  export WRF_RESTART_DIR="$INPUT/normalized"
  RESTART_STARTED_AT="$(date +%s)"
  bash runners/sul/shared/run_sul_restart_segment.sh "$START_HOUR" "$END_HOUR" "$WRF_RESTART_DIR"
  echo "SUL_METRIC restart_forecast_seconds=$(( $(date +%s) - RESTART_STARTED_AT ))"
  OUTPUT_DIR="$ROOT/sul_segment_output"
  test -d "$OUTPUT_DIR"
  test -f "$OUTPUT_DIR/namelist.restart.input"
  cp -f "$OUTPUT_DIR/namelist.restart.input" "$ROOT/sul-namelist.input"
  UPLOAD_DIR="$ROOT/sul_upload_$SEGMENT_INDEX"
  rm -rf "$UPLOAD_DIR"; mkdir -p "$UPLOAD_DIR"
  for f in "$OUTPUT_DIR"/wrfrst_d01_*; do cp -f "$f" "$UPLOAD_DIR/sul-restart-$END_HOUR-$(basename "$f")"; done
  for f in "$OUTPUT_DIR"/wrfout_d01_*; do cp -f "$f" "$UPLOAD_DIR/sul-wrfout-$SEGMENT_INDEX-$(basename "$f")"; done
  for f in "$OUTPUT_DIR"/wrfbdy_d01; do cp -f "$f" "$UPLOAD_DIR/sul-boundary-4km-$(basename "$f")"; done
  cp -f "$UPLOAD_DIR"/sul-restart-* "$ROOT/"
  cp -f "$UPLOAD_DIR"/sul-wrfout-* "$ROOT/"
  cp -f "$UPLOAD_DIR"/sul-boundary-* "$ROOT/"
 : # checkpoint handled by GitHub Actions artifact
else
  python3 - <<'PY'
import datetime as dt, os
now=dt.datetime.now(dt.timezone.utc)
run=now.replace(hour=(now.hour//6)*6, minute=0, second=0, microsecond=0)
if os.environ.get("WRF2_TOMORROW", "0") == "1":
    run += dt.timedelta(hours=24)
open("sul-run.env","w").write(
    f"RUN_DATE={run:%Y%m%d}\nRUN_CYCLE={run:%H}\n"
    f"SOURCE_MODEL={os.environ.get('SOURCE_MODEL','icon')}\n"
    f"MODEL_VARIANT={os.environ.get('MODEL_VARIANT','wrf')}\n"
    f"WRF2_TOMORROW={os.environ.get('WRF2_TOMORROW','0')}\n"
)
PY
  source sul-run.env
 : # checkpoint handled by GitHub Actions artifact
 : # checkpoint handled by GitHub Actions artifact

  export FORCE_RUN_DATE="$RUN_DATE" FORCE_RUN_CYCLE="$RUN_CYCLE"
    export WRF_BOUNDARY_ONLY=0
  COLD_FORECAST_STARTED_AT="$(date +%s)"
  prepare_source 0
  echo "SUL_METRIC cold_start_forecast_seconds=$(( $(date +%s) - COLD_FORECAST_STARTED_AT ))"
  
  test -s wrf_work/run/wrfinput_d01
  test -s wrf_work/run/wrfbdy_d01
  test -n "$(find wrf_work/run -maxdepth 1 -type f -name 'wrfout_d01_*' -size +0c -print -quit)"
  test -n "$(find wrf_work/run -maxdepth 1 -type f -name 'wrfrst_d01_*' -size +0c -print -quit)"

  for f in wrf_work/run/wrfrst_d01_*; do cp -f "$f" "sul-restart-$END_HOUR-$(basename "$f")"; done
  for f in wrf_work/run/wrfout_d01_*; do cp -f "$f" "sul-wrfout-$SEGMENT_INDEX-$(basename "$f")"; done
  for f in wrf_work/run/wrfbdy_d01; do cp -f "$f" "sul-boundary-4km-$(basename "$f")"; done
  cp -f wrf_work/run/namelist.input sul-namelist.input
 : # checkpoint handled by GitHub Actions artifact
fi


# Gera produtos 2D compactos para o frontend sem substituir os wrfout nativos.
if [[ "$COLD_START" == "1" ]]; then
  POST_INPUT="$ROOT/wrf_work/run"
else
  POST_INPUT="$ROOT/sul_segment_output"
fi
if [[ -n "$(find "$POST_INPUT" -maxdepth 1 -type f -name 'wrfout_d01_*' -size +0c -print -quit)" ]]; then
  python3 -m pip install --disable-pip-version-check -q 'numpy>=1.26,<3' 'netCDF4>=1.7,<2' 'xarray>=2024.1,<2027'
  PRODUCT_DIR="$ROOT/sul_products_$SEGMENT_INDEX"
  rm -rf "$PRODUCT_DIR"
  python3 runners/sul/shared/sul_postprocess.py "$POST_INPUT"/wrfout_d01_* --output-dir "$PRODUCT_DIR"
  mv "$PRODUCT_DIR/metadata.json" "sul-products-$SEGMENT_INDEX.json"
 : # checkpoint handled by GitHub Actions artifact
fi

echo "SUL_METRIC segment=F$START_HOUR-F$END_HOUR total_seconds=$(( $(date +%s) - SEGMENT_STARTED_AT ))"
echo "SUL checkpoint F$START_HOUR-F$END_HOUR publicado em $CHECKPOINT_TAG."
