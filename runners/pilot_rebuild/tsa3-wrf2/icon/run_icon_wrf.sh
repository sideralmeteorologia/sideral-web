#!/usr/bin/env bash
set -euo pipefail

: "$GITHUB_WORKSPACE"
: "$WRF_START_HOUR"
: "$WRF_END_HOUR"

ROOT="$GITHUB_WORKSPACE"
RUNNER_DIR="$ROOT/runners/pilot_rebuild/$WRF_PRODUCT_ID"
ICON_REGRID_IMAGE="deutscherwetterdienst/regrid:icon-grids"
RAW_DIR="$ROOT/$WRF_PRODUCT_ID"_icon_source_raw
REG_DIR="$ROOT/$WRF_PRODUCT_ID"_icon_source_regular
REGRID_DIR="$ROOT/$WRF_PRODUCT_ID"_icon_regrid
HOST_UID="$(id -u)"

# Grade regular de 0,125 grau (a malha do ICON tem 13 km), com margem em volta do domínio.
# A média pela área (gencon) usa todas as células; o vizinho mais próximo descartava parte delas.
ICON_SOURCE_XSIZE="${ICON_SOURCE_XSIZE:-109}"
ICON_SOURCE_YSIZE="${ICON_SOURCE_YSIZE:-113}"
ICON_SOURCE_XFIRST="${ICON_SOURCE_XFIRST:--61.0}"
ICON_SOURCE_YFIRST="${ICON_SOURCE_YFIRST:--36.0}"
ICON_SOURCE_XINC="${ICON_SOURCE_XINC:-0.125}"
ICON_SOURCE_YINC="${ICON_SOURCE_YINC:-0.125}"
SOURCE_END_HOUR="${WRF_BOUNDARY_END_HOUR:-$WRF_END_HOUR}"

# Fonte atmosférica: ICON (padrão) ou ECMWF IFS (dados abertos, 0,25 grau). O IFS grava os mesmos
# icon_fNNN.wps.gz, então cache, checkpoint, restart e WPS seguem iguais. Solo continua do GFS.
ATMOS_SOURCE="${TSA_ATMOS_SOURCE:-icon}"
[[ "$ATMOS_SOURCE" == "icon" || "$ATMOS_SOURCE" == "ecmwf" ]] || { echo "Fonte atmosférica desconhecida: $ATMOS_SOURCE" >&2; exit 2; }
if [[ "$ATMOS_SOURCE" == "ecmwf" ]]; then
  [[ "${WRF2_TOMORROW:-0}" == "0" ]] || { echo "ECMWF só está ligado no WRF1 do $WRF_PRODUCT_ID" >&2; exit 2; }
  # Mesma janela do ICON, nos pontos da grade de 0,25 grau do IFS (recorte exato, sem interpolar).
  ECMWF_GRID="$(python3 -c "
x,y,x0,y0,dx,dy=map(float,'$ICON_SOURCE_XSIZE $ICON_SOURCE_YSIZE $ICON_SOURCE_XFIRST $ICON_SOURCE_YFIRST $ICON_SOURCE_XINC $ICON_SOURCE_YINC'.split())
import math
print(f'{math.ceil((x-1)*dx/0.25)+1},{math.ceil((y-1)*dy/0.25)+1},{math.floor(x0*4)/4},{math.floor(y0*4)/4},0.25')")"
  echo "Fonte atmosférica do $WRF_PRODUCT_ID: ECMWF IFS 0,25 grau; janela $ECMWF_GRID"
fi

(( WRF_START_HOUR >= 0 && WRF_END_HOUR > WRF_START_HOUR && WRF_START_HOUR % 3 == 0 && WRF_END_HOUR % 3 == 0 && WRF_END_HOUR <= WRF_FORECAST_HOURS && SOURCE_END_HOUR >= WRF_END_HOUR && SOURCE_END_HOUR % 3 == 0 && SOURCE_END_HOUR <= WRF_FORECAST_HOURS )) || {
  echo "Segmento ICON inválido: F$WRF_START_HOUR-F$WRF_END_HOUR" >&2
  exit 2
}

# The cold start validates the whole forecast; restarts validate their next boundary only.
ICON_VALIDATE_END_HOUR="${WRF_ICON_VALIDATE_END_HOUR:-$SOURCE_END_HOUR}"
(( ICON_VALIDATE_END_HOUR >= SOURCE_END_HOUR && ICON_VALIDATE_END_HOUR <= WRF_FORECAST_HOURS && ICON_VALIDATE_END_HOUR % 3 == 0 )) || {
  echo "Horizonte de validação ICON inválido: F$ICON_VALIDATE_END_HOUR (LBC F$SOURCE_END_HOUR)" >&2
  exit 2
}

# The cold start downloads and regrids every ICON step of the forecast once and
# stores the small regional files in ICON_CACHE_DIR. Restart segments reuse that
# cache instead of contacting DWD hours later, when the pinned source run may no
# longer be published (all failed restarts of 2026-12-01 died in the same
# wall-clock window, at different segments, before reaching WPS).
ICON_CACHE_DIR="${ICON_CACHE_DIR:-}"
ICON_CACHE_MANIFEST="${ICON_CACHE_DIR:+$ICON_CACHE_DIR/icon-cache.env}"
CACHE_HIT=0
# Rodadas iniciadas antes de 23/12/2026 guardaram GRIB em níveis de pressão.
ICON_EXT="wps.gz"
if [[ -n "$ICON_CACHE_DIR" ]] && compgen -G "$ICON_CACHE_DIR/icon_f*.grib2" >/dev/null; then ICON_EXT="grib2"; fi
if [[ "${WRF_BOUNDARY_ONLY:-0}" == "1" && -n "$ICON_CACHE_DIR" && -s "${ICON_CACHE_MANIFEST:-/nonexistent}" && -n "${ICON_SOURCE_DATE:-}" ]]; then
  CACHE_SOURCE_DATE="$(sed -n 's/^ICON_SOURCE_DATE=//p' "$ICON_CACHE_MANIFEST")"
  CACHE_SOURCE_CYCLE="$(sed -n 's/^ICON_SOURCE_CYCLE=//p' "$ICON_CACHE_MANIFEST")"
  CACHE_OFFSET_HOURS="$(sed -n 's/^ICON_OFFSET_HOURS=//p' "$ICON_CACHE_MANIFEST")"
  CACHE_ATMOS="$(sed -n 's/^ATMOS_SOURCE=//p' "$ICON_CACHE_MANIFEST")"
  if [[ "${CACHE_ATMOS:-icon}" == "$ATMOS_SOURCE" && "$CACHE_SOURCE_DATE" == "$ICON_SOURCE_DATE" && "$CACHE_SOURCE_CYCLE" == "$ICON_SOURCE_CYCLE" && "$CACHE_OFFSET_HOURS" == "${ICON_OFFSET_HOURS:-}" ]]; then
    CACHE_HIT=1
    for H in $(seq "$WRF_START_HOUR" 3 "$SOURCE_END_HOUR"); do
      printf -v FH "%03d" "$H"
      EXPECTED_SHA="$(sed -n "s/^SHA256_F${FH}=//p" "$ICON_CACHE_MANIFEST")"
      CACHED="$ICON_CACHE_DIR/icon_f${FH}.$ICON_EXT"
      if [[ -z "$EXPECTED_SHA" || ! -s "$CACHED" ]] || [[ "$(sha256sum "$CACHED" | cut -d' ' -f1)" != "$EXPECTED_SHA" ]]; then
        echo "Cache ICON sem F$FH válido; usando download pinado do DWD" >&2
        CACHE_HIT=0
        break
      fi
    done
  else
    echo "Cache ICON pertence a outra rodada ($CACHE_SOURCE_DATE$CACHE_SOURCE_CYCLE+$CACHE_OFFSET_HOURS); ignorado" >&2
  fi
fi

# Keep source run and offset immutable across every 3-hour segment.
if [[ "$CACHE_HIT" == "1" ]]; then
  # Same consistency contract as the pinned paths below, without a DWD probe.
  TARGET_DATE="${FORCE_RUN_DATE:-${RUN_DATE:-}}"
  TARGET_CYCLE="$(printf '%02d' "$((10#${FORCE_RUN_CYCLE:-${RUN_CYCLE:-0}}))")"
  if [[ "${WRF2_TOMORROW:-0}" == "1" ]]; then
    EXPECTED_SOURCE="$(date -u -d "$TARGET_DATE $TARGET_CYCLE:00 UTC -$ICON_OFFSET_HOURS hours" +%Y%m%d%H)"
    [[ "$ICON_OFFSET_HOURS" =~ ^(24|30|36|42|48|54|60|66)$ && "$EXPECTED_SOURCE" == "${ICON_SOURCE_DATE}${ICON_SOURCE_CYCLE}" ]] || {
      echo "Checkpoint WRF2 inconsistente com o cache ICON: alvo=$TARGET_DATE$TARGET_CYCLE fonte=$ICON_SOURCE_DATE$ICON_SOURCE_CYCLE offset=$ICON_OFFSET_HOURS" >&2
      exit 22
    }
  else
    [[ "$ICON_OFFSET_HOURS" == "0" && "$ICON_SOURCE_DATE" == "$TARGET_DATE" && "$ICON_SOURCE_CYCLE" == "$TARGET_CYCLE" ]] || {
      echo "Checkpoint WRF inconsistente com o cache ICON: fixada=$ICON_SOURCE_DATE$ICON_SOURCE_CYCLE alvo=$TARGET_DATE$TARGET_CYCLE" >&2
      exit 22
    }
  fi
  RUN_DATE="$TARGET_DATE"
  RUN_CYCLE="$TARGET_CYCLE"
  ICON_OFFSET="$ICON_OFFSET_HOURS"
  printf 'RUN_DATE=%s\nRUN_CYCLE=%s\nSOURCE_MODEL=icon\nWRF2_TOMORROW=%s\nICON_SOURCE_DATE=%s\nICON_SOURCE_CYCLE=%s\nICON_OFFSET_HOURS=%s\n' \
    "$RUN_DATE" "$RUN_CYCLE" "${WRF2_TOMORROW:-0}" "$ICON_SOURCE_DATE" "$ICON_SOURCE_CYCLE" "$ICON_OFFSET_HOURS" > "$ROOT/$WRF_PRODUCT_ID-icon-run.env"
  echo "ICON $WRF_PRODUCT_ID: usando cache da rodada fixada $ICON_SOURCE_DATE $ICON_SOURCE_CYCLE Z para F$WRF_START_HOUR-F$SOURCE_END_HOUR"
elif [[ "${WRF2_TOMORROW:-0}" == "1" ]]; then
  TARGET_DATE="${FORCE_RUN_DATE:-${RUN_DATE:-}}"
  TARGET_CYCLE="$(printf '%02d' "$((10#${FORCE_RUN_CYCLE:-${RUN_CYCLE:-0}}))")"
  [[ "$TARGET_DATE" =~ ^[0-9]{8}$ && "$TARGET_CYCLE" =~ ^(00|06|12|18)$ ]] || {
    echo "WRF2 $WRF_PRODUCT_ID: data/ciclo alvo de amanhã inválidos: $TARGET_DATE $TARGET_CYCLE" >&2
    exit 21
  }
  SELECTION_ENV="$ROOT/$WRF_PRODUCT_ID-icon-source-run.env"
  SELECTED_ICON=0
  if [[ -n "${ICON_SOURCE_DATE:-}" || -n "${ICON_SOURCE_CYCLE:-}" || -n "${ICON_OFFSET_HOURS:-}" ]]; then
    [[ -n "${ICON_SOURCE_DATE:-}" && -n "${ICON_SOURCE_CYCLE:-}" && -n "${ICON_OFFSET_HOURS:-}" ]] || {
      echo "Checkpoint WRF2 contém contrato ICON parcial" >&2
      exit 22
    }
    [[ "$ICON_OFFSET_HOURS" =~ ^(24|30|36|42|48|54|60|66)$ ]] || {
      echo "Deslocamento ICON WRF2 inválido no checkpoint: $ICON_OFFSET_HOURS" >&2
      exit 22
    }
    EXPECTED_SOURCE="$(date -u -d "$TARGET_DATE $TARGET_CYCLE:00 UTC -$ICON_OFFSET_HOURS hours" +%Y%m%d%H)"
    [[ "$EXPECTED_SOURCE" == "${ICON_SOURCE_DATE}${ICON_SOURCE_CYCLE}" ]] || {
      echo "Checkpoint WRF2 inconsistente: alvo=$TARGET_DATE$TARGET_CYCLE fonte=$ICON_SOURCE_DATE$ICON_SOURCE_CYCLE offset=$ICON_OFFSET_HOURS" >&2
      exit 22
    }
    echo "WRF2 $WRF_PRODUCT_ID: mantendo ICON fonte fixada $ICON_SOURCE_DATE $ICON_SOURCE_CYCLE Z; offset=$ICON_OFFSET_HOURS h"
    python3 "$RUNNER_DIR/icon/select_icon_run.py" \
      --start-hour "$((WRF_START_HOUR+ICON_OFFSET_HOURS))" \
      --end-hour "$((SOURCE_END_HOUR+ICON_OFFSET_HOURS))" \
      --date "$ICON_SOURCE_DATE" --cycle "$ICON_SOURCE_CYCLE" --output "$SELECTION_ENV"
    source "$SELECTION_ENV"
    [[ "$RUN_DATE" == "$ICON_SOURCE_DATE" && "$RUN_CYCLE" == "$ICON_SOURCE_CYCLE" ]] || {
      echo "Seletor ICON alterou a rodada WRF2 fixada" >&2
      exit 23
    }
    ICON_OFFSET="$ICON_OFFSET_HOURS"
    SELECTED_ICON=1
  else
    # On the cold start, require the chosen source run to cover the full forecast.
    for SOURCE_OFFSET in 24 30 36 42 48 54 60 66; do
      SOURCE_BASE="$(date -u -d "$TARGET_DATE $TARGET_CYCLE:00 UTC -$SOURCE_OFFSET hours" +%Y%m%d%H)"
      ICON_SOURCE_DATE="${SOURCE_BASE:0:8}"
      ICON_SOURCE_CYCLE="${SOURCE_BASE:8:2}"
      echo "WRF2 $WRF_PRODUCT_ID: verificando ICON fonte $ICON_SOURCE_DATE $ICON_SOURCE_CYCLE Z; offset=$SOURCE_OFFSET h"
      if python3 "$RUNNER_DIR/icon/select_icon_run.py" \
        --start-hour "$((WRF_START_HOUR+SOURCE_OFFSET))" \
        --end-hour "$((ICON_VALIDATE_END_HOUR+SOURCE_OFFSET))" \
        --date "$ICON_SOURCE_DATE" --cycle "$ICON_SOURCE_CYCLE" --output "$SELECTION_ENV"; then
        source "$SELECTION_ENV"
        ICON_SOURCE_DATE="$RUN_DATE"
        ICON_SOURCE_CYCLE="$RUN_CYCLE"
        ICON_OFFSET="$SOURCE_OFFSET"
        SELECTED_ICON=1
        break
      fi
      echo "WRF2 $WRF_PRODUCT_ID: ICON $ICON_SOURCE_DATE $ICON_SOURCE_CYCLE Z sem cobertura completa; tentando ciclo anterior."
    done
  fi
  [[ "$SELECTED_ICON" == "1" ]] || {
    echo "WRF2 $WRF_PRODUCT_ID: nenhum ciclo ICON completo para validade $TARGET_DATE $TARGET_CYCLE" >&2
    exit 23
  }
  RUN_DATE="$TARGET_DATE"
  RUN_CYCLE="$TARGET_CYCLE"
  ICON_OFFSET_HOURS="$ICON_OFFSET"
  printf 'RUN_DATE=%s\nRUN_CYCLE=%s\nSOURCE_MODEL=icon\nWRF2_TOMORROW=1\nICON_SOURCE_DATE=%s\nICON_SOURCE_CYCLE=%s\nICON_OFFSET_HOURS=%s\n' \
    "$RUN_DATE" "$RUN_CYCLE" "$ICON_SOURCE_DATE" "$ICON_SOURCE_CYCLE" "$ICON_OFFSET_HOURS" > "$ROOT/$WRF_PRODUCT_ID-icon-run.env"
else
  SELECTION_ENV="$ROOT/$WRF_PRODUCT_ID-icon-source-run.env"
  SELECTION_ARGS=(--start-hour "$WRF_START_HOUR" --end-hour "$ICON_VALIDATE_END_HOUR" --output "$SELECTION_ENV")
  if [[ -n "${ICON_SOURCE_DATE:-}" || -n "${ICON_SOURCE_CYCLE:-}" || -n "${ICON_OFFSET_HOURS:-}" ]]; then
    [[ -n "${ICON_SOURCE_DATE:-}" && -n "${ICON_SOURCE_CYCLE:-}" && "${ICON_OFFSET_HOURS:-}" == "0" ]] || {
      echo "Checkpoint WRF contém contrato ICON parcial/inválido" >&2
      exit 22
    }
    TARGET_DATE="${FORCE_RUN_DATE:-${RUN_DATE:-}}"
    TARGET_CYCLE="$(printf '%02d' "$((10#${FORCE_RUN_CYCLE:-${RUN_CYCLE:-0}}))")"
    [[ "$ICON_SOURCE_DATE" == "$TARGET_DATE" && "$ICON_SOURCE_CYCLE" == "$TARGET_CYCLE" ]] || {
      echo "Checkpoint WRF mudou a rodada-base: fixada=$ICON_SOURCE_DATE$ICON_SOURCE_CYCLE alvo=$TARGET_DATE$TARGET_CYCLE" >&2
      exit 22
    }
    # Deliberately omit --allow-fallback after the first segment.
    SELECTION_ARGS+=(--date "$ICON_SOURCE_DATE" --cycle "$ICON_SOURCE_CYCLE")
  elif [[ -n "${FORCE_RUN_DATE:-}" && -n "${FORCE_RUN_CYCLE:-}" ]]; then
    # Only the cold start may fall back, before its selected cycle is checkpointed.
    SELECTION_ARGS+=(--date "$FORCE_RUN_DATE" --cycle "$FORCE_RUN_CYCLE")
    # Um ciclo pedido explicitamente (WRF_FORCE_CYCLE) nunca é trocado por outro.
    [[ -n "${WRF_FORCE_CYCLE:-}" ]] || SELECTION_ARGS+=(--allow-fallback)
  fi
  if [[ "$ATMOS_SOURCE" == "ecmwf" ]]; then
    python3 "$RUNNER_DIR/ecmwf/ecmwf_levels.py" select "${SELECTION_ARGS[@]}"
  else
    python3 "$RUNNER_DIR/icon/select_icon_run.py" "${SELECTION_ARGS[@]}"
  fi
  source "$SELECTION_ENV"
  ICON_SOURCE_DATE="$RUN_DATE"
  ICON_SOURCE_CYCLE="$RUN_CYCLE"
  ICON_OFFSET="0"
  ICON_OFFSET_HOURS="0"
  printf 'RUN_DATE=%s\nRUN_CYCLE=%s\nSOURCE_MODEL=icon\nWRF2_TOMORROW=0\nICON_SOURCE_DATE=%s\nICON_SOURCE_CYCLE=%s\nICON_OFFSET_HOURS=%s\n' \
    "$RUN_DATE" "$RUN_CYCLE" "$ICON_SOURCE_DATE" "$ICON_SOURCE_CYCLE" "$ICON_OFFSET_HOURS" > "$ROOT/$WRF_PRODUCT_ID-icon-run.env"
fi
echo "ICON $WRF_PRODUCT_ID selecionado: fonte $ICON_SOURCE_DATE $ICON_SOURCE_CYCLE Z offset=$ICON_OFFSET h; validade WRF $RUN_DATE $RUN_CYCLE Z"
rm -rf "$RAW_DIR" "$REG_DIR" "$REGRID_DIR"
mkdir -p "$RAW_DIR" "$REG_DIR" "$REGRID_DIR"

# Cold start: fetch the whole validated forecast once. Restarts without a cache
# keep the previous behaviour and fetch only their own boundary window.
FETCH_END_HOUR="$SOURCE_END_HOUR"
if [[ "${WRF_BOUNDARY_ONLY:-0}" == "0" && -n "$ICON_CACHE_DIR" ]]; then
  FETCH_END_HOUR="$ICON_VALIDATE_END_HOUR"
fi

fetch_and_regrid_step() {
  local H="$1" FH
  printf -v FH "%03d" "$H"
  if [[ "$ATMOS_SOURCE" == "ecmwf" ]]; then
    python3 "$RUNNER_DIR/ecmwf/ecmwf_levels.py" step --date "$ICON_SOURCE_DATE" --cycle "$ICON_SOURCE_CYCLE" --step "$H" \
      --grid "$ECMWF_GRID" --terrain-cache "$REGRID_DIR/ifs_terrain.npy" --output "$REG_DIR/icon_f${FH}.wps.gz"
    return
  fi
  python3 "$RUNNER_DIR/icon/icon_model_levels.py" --date "$ICON_SOURCE_DATE" --cycle "$ICON_SOURCE_CYCLE" --step "$((H+ICON_OFFSET))" \
    --weights "$REGRID_DIR/icon_weights.nc" --hhl-cache "$REGRID_DIR/hhl.npy" \
    --grid "$ICON_SOURCE_XSIZE,$ICON_SOURCE_YSIZE,$ICON_SOURCE_XFIRST,$ICON_SOURCE_YFIRST,$ICON_SOURCE_XINC,$ICON_SOURCE_YINC" \
    --output "$REG_DIR/icon_f${FH}.wps.gz"
}

if [[ "$CACHE_HIT" == "1" ]]; then
  for H in $(seq "$WRF_START_HOUR" 3 "$SOURCE_END_HOUR"); do
    printf -v FH "%03d" "$H"
    cp -f "$ICON_CACHE_DIR/icon_f${FH}.$ICON_EXT" "$REG_DIR/icon_f${FH}.$ICON_EXT"
  done
else
  ICON_EXT="wps.gz"
  cat > "$REGRID_DIR/target_grid.txt" <<EOF
gridtype = lonlat
xsize = $ICON_SOURCE_XSIZE
ysize = $ICON_SOURCE_YSIZE
xfirst = $ICON_SOURCE_XFIRST
xinc = $ICON_SOURCE_XINC
yfirst = $ICON_SOURCE_YFIRST
yinc = $ICON_SOURCE_YINC
EOF

  [[ "$ATMOS_SOURCE" == "ecmwf" ]] || docker pull "$ICON_REGRID_IMAGE"
  [[ "$ATMOS_SOURCE" == "ecmwf" ]] || docker run --rm --user "$HOST_UID:$HOST_UID" -v "$REGRID_DIR:/work" "$ICON_REGRID_IMAGE" cdo gencon,/work/target_grid.txt /data/grids/icon/icon_grid.nc /work/icon_weights.nc

  # Nothing reaches WPS until every step of FETCH_END_HOUR is present and valid.
  echo "$ATMOS_SOURCE $WRF_PRODUCT_ID: baixando e regradeando F$WRF_START_HOUR-F$FETCH_END_HOUR antes do WPS"
  for H in $(seq "$WRF_START_HOUR" 3 "$FETCH_END_HOUR"); do
    fetch_and_regrid_step "$H"
  done

  if [[ "${WRF_BOUNDARY_ONLY:-0}" == "0" && -n "$ICON_CACHE_DIR" ]]; then
    rm -rf "$ICON_CACHE_DIR"
    mkdir -p "$ICON_CACHE_DIR"
    {
      printf 'ICON_SOURCE_DATE=%s\nICON_SOURCE_CYCLE=%s\nICON_OFFSET_HOURS=%s\nATMOS_SOURCE=%s\n' "$ICON_SOURCE_DATE" "$ICON_SOURCE_CYCLE" "$ICON_OFFSET" "$ATMOS_SOURCE"
      for H in $(seq "$WRF_START_HOUR" 3 "$FETCH_END_HOUR"); do
        printf -v FH "%03d" "$H"
        cp -f "$REG_DIR/icon_f${FH}.wps.gz" "$ICON_CACHE_DIR/icon_f${FH}.wps.gz"
        printf 'SHA256_F%s=%s\n' "$FH" "$(sha256sum "$ICON_CACHE_DIR/icon_f${FH}.wps.gz" | cut -d' ' -f1)"
      done
    } > "$ICON_CACHE_MANIFEST.tmp"
    mv -f "$ICON_CACHE_MANIFEST.tmp" "$ICON_CACHE_MANIFEST"
    echo "ICON $WRF_PRODUCT_ID: cache regional F$WRF_START_HOUR-F$FETCH_END_HOUR gravado ($(du -sh "$ICON_CACHE_DIR" | cut -f1))"
  fi
fi

# Continuação (WRF2): o WRF1 guarda já no início as horas que o WRF2 vai usar depois,
# porque o DWD apaga a rodada do ICON antes de o WRF1 terminar. Aqui só o cache interessa.
if [[ "${WRF_ICON_FETCH_ONLY:-0}" == "1" ]]; then
  [[ "$CACHE_HIT" == "0" && -s "${ICON_CACHE_MANIFEST:-/nonexistent}" ]] || { echo "Cache ICON da continuação não foi gravado" >&2; exit 25; }
  exit 0
fi

# WPS receives only the steps of this segment's boundary window.
WINDOW_DIR="$REG_DIR/window"
rm -rf "$WINDOW_DIR"
mkdir -p "$WINDOW_DIR"
for H in $(seq "$WRF_START_HOUR" 3 "$SOURCE_END_HOUR"); do
  printf -v FH "%03d" "$H"
  test -s "$REG_DIR/icon_f${FH}.$ICON_EXT" || { echo "Arquivo regional ICON F$FH ausente para o WPS" >&2; exit 22; }
  ln -f "$REG_DIR/icon_f${FH}.$ICON_EXT" "$WINDOW_DIR/icon_f${FH}.$ICON_EXT"
done

export SOURCE_MODEL=icon RUN_DATE RUN_CYCLE WRF_START_HOUR WRF_END_HOUR WRF_BOUNDARY_END_HOUR="$SOURCE_END_HOUR"
export WRF_HISTORY_INTERVAL_MINUTES="${WRF_HISTORY_INTERVAL_MINUTES:-60}"
export WRF_DX_METERS="${WRF_DX_METERS:-4000}" WRF_DY_METERS="${WRF_DY_METERS:-4000}" WRF_E_WE="${WRF_E_WE:-271}" WRF_E_SN="${WRF_E_SN:-335}" WRF_TIME_STEP="${WRF_TIME_STEP:-24}"
export WRF_REF_LAT="${WRF_REF_LAT:--28.0}" WRF_REF_LON="${WRF_REF_LON:--53.5}" WRF_STAND_LON="${WRF_STAND_LON:--53.5}"
export SOURCE_DIR="$WINDOW_DIR"
export SOURCE_VTABLE="$RUNNER_DIR/icon/Vtable.ICONp"
bash "$RUNNER_DIR/shared/run_wrf_with_source.sh"
