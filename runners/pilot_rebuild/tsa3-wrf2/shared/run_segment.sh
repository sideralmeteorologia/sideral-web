#!/usr/bin/env bash
set -euo pipefail

START_HOUR="$1"
END_HOUR="$2"
SEGMENT_INDEX="$3"
COLD_START="$4"
: "$GITHUB_WORKSPACE" "$GH_TOKEN" "$CHECKPOINT_TAG" "$WRF_PRODUCT_ID"

ROOT="$GITHUB_WORKSPACE"
PRODUCT_ID="$WRF_PRODUCT_ID"
RUNNER_DIR="$ROOT/runners/pilot_rebuild/$PRODUCT_ID"
source "$RUNNER_DIR/profile.env"

: "$MODEL_VARIANT" "$WRF2_TOMORROW" "$WRF_FORECAST_HOURS"
[[ "$SOURCE_MODEL" == "icon" ]] || { echo "Fonte atmosférica não permitida: $SOURCE_MODEL" >&2; exit 2; }
[[ "$MODEL_VARIANT" == "wrf" || "$MODEL_VARIANT" == "wrf2" ]] || { echo "MODEL_VARIANT inválida" >&2; exit 2; }
[[ "$WRF2_TOMORROW" == "0" || "$WRF2_TOMORROW" == "1" ]] || { echo "WRF2_TOMORROW inválido" >&2; exit 2; }
[[ "$MODEL_VARIANT" == "wrf2" || "$WRF2_TOMORROW" == "0" ]] || { echo "WRF1 não pode usar validade de amanhã" >&2; exit 2; }
(( START_HOUR >= 0 && END_HOUR > START_HOUR && END_HOUR <= WRF_FORECAST_HOURS && START_HOUR % 3 == 0 && END_HOUR % 3 == 0 )) || {
  echo "Intervalo inválido para $PRODUCT_ID: F$START_HOUR-F$END_HOUR; máximo F$WRF_FORECAST_HOURS" >&2
  exit 2
}
[[ "$COLD_START" == "0" || "$COLD_START" == "1" ]] || { echo "COLD_START deve ser 0 ou 1" >&2; exit 2; }

export SOURCE_MODEL MODEL_VARIANT WRF2_TOMORROW
export WRF_TARGET_RESOLUTION_KM WRF_DX_METERS WRF_DY_METERS WRF_E_WE WRF_E_SN
export WRF_TIME_STEP WRF_HISTORY_INTERVAL_MINUTES WRF_MPI_PROCS
export WRF_REF_LAT WRF_REF_LON WRF_STAND_LON
export ICON_SOURCE_XSIZE ICON_SOURCE_YSIZE ICON_SOURCE_XFIRST ICON_SOURCE_YFIRST ICON_SOURCE_XINC ICON_SOURCE_YINC
export WRF_PRODUCT_MODEL WRF_PRODUCT_MODEL_WRF2 WRF_PRODUCT_KEY WRF_PRODUCT_KEY_WRF2
export WRF_FORECAST_HOURS WRF_APPROX_LON_MIN WRF_APPROX_LON_MAX WRF_APPROX_LAT_MIN WRF_APPROX_LAT_MAX
export WRF_SCHEDULED_CYCLE
export WRF_MP_PHYSICS WRF_MOIST_ADV_OPT WRF_SCALAR_ADV_OPT WRF_HAILCAST WRF_SOUNDING_TARGET_KM
export WRF_SEVERE_EDGE_POINTS WRF_UH_SIGNED
# Só inverte o sinal da helicidade se a imagem guardar o valor com sinal; senão os números mentiriam.
if [[ "${WRF_UH_SIGNED:-0}" == "1" ]] && [[ "$(docker run --rm --entrypoint printenv "${SIDERAL_WRF_IMAGE:-none}" WRF_UH_SIGNED 2>/dev/null)" != "1" ]]; then
  echo "::warning::Imagem WRF sem UH_SIGNED=1: updraftHelicityMax fica como o WRF entrega (só valores positivos)."
  export WRF_UH_SIGNED=0
fi

bash "$RUNNER_DIR/shared/ensure_swap.sh"
# Memória e disco do segmento inteiro no fim do log: a grade do TSA fica perto do limite da máquina.
WATCH_FILE="${RUNNER_TEMP:-/tmp}/$PRODUCT_ID-recursos.txt"
bash "$RUNNER_DIR/shared/resource_watch.sh" "$WATCH_FILE" 5 &
WATCH_PID=$!
finish_watch() {
  kill "$WATCH_PID" 2>/dev/null || true
  echo "[$PRODUCT_ID] F$START_HOUR-F$END_HOUR: $(cat "$WATCH_FILE" 2>/dev/null || echo 'recursos não medidos')"
  if [[ -n "${GITHUB_STEP_SUMMARY:-}" && -s "$WATCH_FILE" ]]; then
    { echo "**$PRODUCT_ID F$START_HOUR-F$END_HOUR**: $(cat "$WATCH_FILE")"; echo; } >> "$GITHUB_STEP_SUMMARY"
  fi
}
# Publicação hora a hora (live_publish.py): extrai e publica cada horário enquanto o WRF
# integra. LIVE_HOURLY_PUBLISH=1 publica (main); LIVE_HOURLY_PUBLISH=dry só ensaia.
LIVE_PID=""
LIVE_WORK="${RUNNER_TEMP:-/tmp}/$PRODUCT_ID-ao-vivo"
start_live() {  # $1 = pasta onde o WRF grava os wrfout; $2 = 1 para incluir o horário inicial
  [[ "${LIVE_HOURLY_PUBLISH:-0}" == "1" || "${LIVE_HOURLY_PUBLISH:-0}" == "dry" ]] || return 0
  local label="$WRF_PRODUCT_MODEL" key="$WRF_PRODUCT_KEY" extra=()
  if [[ "$MODEL_VARIANT" == "wrf2" ]]; then label="$WRF_PRODUCT_MODEL_WRF2"; key="$WRF_PRODUCT_KEY_WRF2"; fi
  [[ "$2" == "1" ]] && extra+=(--include-start)
  [[ "$LIVE_HOURLY_PUBLISH" == "dry" ]] && extra+=(--dry-run)
  [[ -n "${LIVE_PREV_ARTIFACTS:-}" ]] && extra+=(--prev-artifacts "$LIVE_PREV_ARTIFACTS")
  rm -rf "$LIVE_WORK"; mkdir -p "$LIVE_WORK"
  WRF_PRODUCT_MODEL="$label" WRF_PRODUCT_KEY="$key" SEGMENT_INDEX="$SEGMENT_INDEX" \
    python3 "$RUNNER_DIR/shared/live_publish.py" --watch-dir "$1" --init "$RUN_DATE$RUN_CYCLE" \
      --start-hour "$START_HOUR" --end-hour "$END_HOUR" --segment-index "$SEGMENT_INDEX" \
      --work "$LIVE_WORK" "${extra[@]}" &
  LIVE_PID=$!
}
stop_live() {  # espera o vigia terminar o que estiver fazendo (até 8 min), sem nunca falhar
  [[ -n "$LIVE_PID" ]] || return 0
  touch "$LIVE_WORK/stop"
  local waited=0
  while kill -0 "$LIVE_PID" 2>/dev/null && (( waited < 480 )); do sleep 5; waited=$((waited + 5)); done
  kill "$LIVE_PID" 2>/dev/null || true
  wait "$LIVE_PID" 2>/dev/null || true
  LIVE_PID=""
  rm -rf "$LIVE_WORK"
}
trap 'stop_live; finish_watch' EXIT

INPUT="$ROOT/$PRODUCT_ID"_restart_input
RUN_ENV="$ROOT/$PRODUCT_ID-run.env"
export RUN_ENV_PATH="$RUN_ENV"
# Regional ICON GRIBs written by the cold start and reused by every restart.
# The workflow points restarts at the downloaded copy of the cold-start cache.
export ICON_CACHE_DIR="${ICON_CACHE_DIR:-$ROOT/${PRODUCT_ID}_icon_cache}"
NAMELIST_NAME="$PRODUCT_ID-namelist.input"
BOUNDARY_NAME="$PRODUCT_ID-boundary-$WRF_TARGET_RESOLUTION_KM"km-wrfbdy_d01
POST_INPUT=""
mkdir -p "$INPUT"

source "$RUNNER_DIR/shared/ensure_eccodes_tools.sh"
for tool in grib_set grib_copy grib_count; do
  command -v "$tool" >/dev/null || { echo "ecCodes/$tool indisponível" >&2; exit 10; }
done

prepare_source() {
  boundary_only="$1"
  export WRF_BOUNDARY_ONLY="$boundary_only"
  if [[ "$boundary_only" == "0" ]]; then
    # The cold start locks one ICON source that covers the complete forecast.
    export WRF_ICON_VALIDATE_END_HOUR="$WRF_FORECAST_HOURS"
  else
    # Restarts validate only the boundary window they are about to consume.
    export WRF_ICON_VALIDATE_END_HOUR="$BOUNDARY_GROUP_END"
  fi
  bash "$RUNNER_DIR/icon/run_icon_wrf.sh"
  test -s "$ROOT/$PRODUCT_ID-icon-run.env" || {
    echo "Contrato da rodada ICON ausente para $PRODUCT_ID" >&2
    exit 23
  }
  source "$ROOT/$PRODUCT_ID-icon-run.env"
  : "$RUN_DATE" "$RUN_CYCLE" "$ICON_SOURCE_DATE" "$ICON_SOURCE_CYCLE" "$ICON_OFFSET_HOURS"
  export RUN_DATE RUN_CYCLE ICON_SOURCE_DATE ICON_SOURCE_CYCLE ICON_OFFSET_HOURS
  printf 'RUN_DATE=%s\nRUN_CYCLE=%s\nSOURCE_MODEL=icon\nMODEL_VARIANT=%s\nWRF2_TOMORROW=%s\nICON_SOURCE_DATE=%s\nICON_SOURCE_CYCLE=%s\nICON_OFFSET_HOURS=%s\n' \
    "$RUN_DATE" "$RUN_CYCLE" "$MODEL_VARIANT" "$WRF2_TOMORROW" \
    "$ICON_SOURCE_DATE" "$ICON_SOURCE_CYCLE" "$ICON_OFFSET_HOURS" > "$RUN_ENV"
}

BOUNDARY_GROUP_END=$END_HOUR   # contorno do ICON até o fim do segmento (3 ou 6 h)
(( BOUNDARY_GROUP_END > WRF_FORECAST_HOURS )) && BOUNDARY_GROUP_END="$WRF_FORECAST_HOURS"
export WRF_START_HOUR="$START_HOUR" WRF_END_HOUR="$END_HOUR"
export WRF_BOUNDARY_END_HOUR="$BOUNDARY_GROUP_END"
export WRF_RUN_HOURS=$((END_HOUR-START_HOUR))

if [[ "$COLD_START" == "1" ]]; then
  python3 - <<'PY'
import datetime as dt, os
now = dt.datetime.now(dt.timezone.utc)
scheduled = os.environ.get("WRF_SCHEDULED_CYCLE", "")
forced = os.environ.get("WRF_FORCE_CYCLE", "").strip()   # AAAAMMDDHH: repete um caso passado (testes)
if forced:
    run = dt.datetime.strptime(forced, "%Y%m%d%H").replace(tzinfo=dt.timezone.utc)
    if run.hour % 6:
        raise SystemExit(f"Ciclo forçado inválido: {forced}")
elif scheduled in {"00", "06", "12", "18"}:
    run = now.replace(hour=int(scheduled), minute=0, second=0, microsecond=0)
else:
    run = now.replace(hour=(now.hour // 6) * 6, minute=0, second=0, microsecond=0)
if os.environ.get("WRF2_TOMORROW", "0") == "1":
    run += dt.timedelta(hours=24)
with open(os.environ["RUN_ENV_PATH"], "w", encoding="utf-8") as out:
    out.write(f"RUN_DATE={run:%Y%m%d}\nRUN_CYCLE={run:%H}\n")
PY
  source "$RUN_ENV"
  export RUN_DATE RUN_CYCLE
  export FORCE_RUN_DATE="$RUN_DATE" FORCE_RUN_CYCLE="$RUN_CYCLE"
  echo "[$PRODUCT_ID] cold start F$START_HOUR-F$END_HOUR; validade ICON=$RUN_DATE $RUN_CYCLE Z"
  if [[ "${WRF_BENCH_ONLY:-0}" == "1" ]]; then
    # Teste de custo: prepara os met_em e compara as microfísicas; não faz a previsão.
    prepare_source 1
    bash "${WRF_BENCH_SCRIPT:-$RUNNER_DIR/shared/bench_microphysics.sh}" "$ROOT/wrf_work" "$RUNNER_DIR/shared/ensure_wrf_runtime.sh"
    exit $?
  fi
  start_live "$ROOT/wrf_work/run" 1
  prepare_source 0
  stop_live
  POST_INPUT="$ROOT/wrf_work/run"
  test -s "$POST_INPUT/wrfinput_d01" || { echo "wrfinput_d01 ausente após REAL.EXE" >&2; exit 28; }
  test -s "$POST_INPUT/wrfbdy_d01" || { echo "wrfbdy_d01 ausente após REAL.EXE" >&2; exit 27; }
  test -s "$POST_INPUT/namelist.input" || { echo "namelist.input ausente após WPS/REAL" >&2; exit 29; }
  cp -f "$POST_INPUT/namelist.input" "$ROOT/$NAMELIST_NAME"
  cp -f "$POST_INPUT/wrfbdy_d01" "$ROOT/$BOUNDARY_NAME"
  RST_COUNT="$(find "$POST_INPUT" -maxdepth 1 -type f -name 'wrfrst_d01_*' -size +0c | wc -l)"
  [[ "$RST_COUNT" -eq 1 ]] || { echo "Esperado exatamente um restart no segmento frio; encontrados $RST_COUNT" >&2; exit 30; }
  for f in "$POST_INPUT"/wrfrst_d01_*; do cp -f "$f" "$ROOT/$PRODUCT_ID-restart-$END_HOUR-$(basename "$f")"; done
else
  test -s "$INPUT/$PRODUCT_ID-run.env" || { echo "Checkpoint sem arquivo de ciclo" >&2; exit 24; }
  source "$INPUT/$PRODUCT_ID-run.env"
  : "$ICON_SOURCE_DATE" "$ICON_SOURCE_CYCLE" "$ICON_OFFSET_HOURS"
  export RUN_DATE RUN_CYCLE SOURCE_MODEL ICON_SOURCE_DATE ICON_SOURCE_CYCLE ICON_OFFSET_HOURS
  rm -rf "$INPUT/normalized"
  mkdir -p "$INPUT/normalized"
  RST_COUNT="$(find "$INPUT" -maxdepth 1 -type f -name "$PRODUCT_ID-restart-$START_HOUR-wrfrst_d01_*" -size +0c | wc -l)"
  [[ "$RST_COUNT" -eq 1 ]] || { echo "Checkpoint F$START_HOUR: esperado exatamente um restart, encontrados $RST_COUNT" >&2; exit 25; }
  for f in "$INPUT"/"$PRODUCT_ID"-restart-"$START_HOUR"-wrfrst_d01_*; do
    native="$(basename "$f" | sed -E "s/^$PRODUCT_ID-restart-$START_HOUR-//; s/_([0-9]{2})[.]([0-9]{2})[.]([0-9]{2})$/_\\1:\\2:\\3/")"
    cp -f "$f" "$INPUT/normalized/$native"
  done
  test -s "$INPUT/$NAMELIST_NAME" || { echo "Namelist do checkpoint ausente" >&2; exit 26; }
  test -s "$INPUT/$BOUNDARY_NAME" || { echo "Boundary do checkpoint ausente" >&2; exit 27; }
  cp -f "$INPUT/$NAMELIST_NAME" "$INPUT/normalized/namelist.input"
  cp -f "$INPUT/$BOUNDARY_NAME" "$INPUT/normalized/wrfbdy_d01"
  export FORCE_RUN_DATE="$RUN_DATE" FORCE_RUN_CYCLE="$RUN_CYCLE"
  export WRF_START_HOUR="$START_HOUR" WRF_END_HOUR="$END_HOUR"
  export WRF_BOUNDARY_END_HOUR="$BOUNDARY_GROUP_END"
  echo "[$PRODUCT_ID] preparando LBC ICON F$START_HOUR-F$END_HOUR"
  prepare_source 1
  test -s "$ROOT/wrf_work/run/wrfbdy_d01" || { echo "ICON/WPS não gerou wrfbdy_d01" >&2; exit 27; }
  test -s "$ROOT/wrf_work/run/wrfinput_d01" || { echo "ICON/WPS não gerou wrfinput_d01" >&2; exit 28; }
  cp -f "$ROOT/wrf_work/run/wrfbdy_d01" "$INPUT/normalized/wrfbdy_d01"
  export WRF_RESTART_DIR="$INPUT/normalized"
  start_live "$ROOT/$PRODUCT_ID"_restart_work/run 0
  bash "$RUNNER_DIR/shared/run_restart_segment.sh" "$START_HOUR" "$END_HOUR" "$WRF_RESTART_DIR"
  stop_live
  POST_INPUT="$ROOT/$PRODUCT_ID"_segment_output
  test -s "$POST_INPUT/namelist.restart.input" || { echo "Namelist de restart não foi preservado" >&2; exit 29; }
  cp -f "$POST_INPUT/namelist.restart.input" "$ROOT/$NAMELIST_NAME"
  cp -f "$POST_INPUT/wrfbdy_d01" "$ROOT/$BOUNDARY_NAME"
  RST_COUNT="$(find "$POST_INPUT" -maxdepth 1 -type f -name 'wrfrst_d01_*' -size +0c | wc -l)"
  [[ "$RST_COUNT" -eq 1 ]] || { echo "Esperado exatamente um restart ao fim do segmento; encontrados $RST_COUNT" >&2; exit 30; }
  for f in "$POST_INPUT"/wrfrst_d01_*; do cp -f "$f" "$ROOT/$PRODUCT_ID-restart-$END_HOUR-$(basename "$f")"; done
fi

[[ -n "$POST_INPUT" ]] || POST_INPUT="$ROOT/wrf_work/run"
test -d "$POST_INPUT" || { echo "Pasta de WRFOUT ausente: $POST_INPUT" >&2; exit 31; }
WRFOUT_COUNT="$(find "$POST_INPUT" -maxdepth 1 -type f -name 'wrfout_d01_*' -size +0c | wc -l)"
(( WRFOUT_COUNT > 0 )) || { echo "Nenhum WRFOUT válido em F$START_HOUR-F$END_HOUR" >&2; exit 32; }
for f in "$POST_INPUT"/wrfout_d01_*; do
  [[ -s "$f" ]] || continue
  cp -f "$f" "$ROOT/$PRODUCT_ID-wrfout-$SEGMENT_INDEX-$(basename "$f")"
done

python3 -c "import numpy, netCDF4, xarray, requests"
PRODUCT_DIR="$ROOT/$PRODUCT_ID"_products_"$SEGMENT_INDEX"
rm -rf "$PRODUCT_DIR"
MODEL_LABEL="$WRF_PRODUCT_MODEL"
PRODUCT_KEY="$WRF_PRODUCT_KEY"
if [[ "$MODEL_VARIANT" == "wrf2" ]]; then
  MODEL_LABEL="$WRF_PRODUCT_MODEL_WRF2"
  PRODUCT_KEY="$WRF_PRODUCT_KEY_WRF2"
fi
export WRF_PRODUCT_MODEL="$MODEL_LABEL" WRF_PRODUCT_KEY="$PRODUCT_KEY"
python3 "$RUNNER_DIR/shared/postprocess.py" "$POST_INPUT"/wrfout_d01_* --output-dir "$PRODUCT_DIR"
cp -f "$RUNNER_DIR/catalogs/$MODEL_VARIANT.json" "$PRODUCT_DIR/variable_catalog.json"
mv "$PRODUCT_DIR/metadata.json" "$ROOT/$PRODUCT_ID-products-$SEGMENT_INDEX.json"

echo "[$PRODUCT_ID] F$START_HOUR-F$END_HOUR concluído; WRFOUTs=$WRFOUT_COUNT"
