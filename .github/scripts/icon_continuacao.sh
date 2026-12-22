#!/usr/bin/env bash
# Baixa e regradeia as horas do ICON que o WRF2 usa depois do fim do WRF1.
# Uso: icon_continuacao.sh <produto-wrf2> <rodada do WRF1> <pasta de saída>
# A rodada do ICON é a mesma do WRF1, lida do cache que o primeiro segmento dele guardou.
set -euo pipefail
PRODUCT="$1" BASE_RUN="$2" OUT="$3"
ROOT="${GITHUB_WORKSPACE:?}"
base="${PRODUCT%-wrf2}"
work="$(mktemp -d "${RUNNER_TEMP:-/tmp}/icon-base.XXXXXX")"

gh run download "$BASE_RUN" -R "$GITHUB_REPOSITORY" -n "wrf-$base-icon-cache-$BASE_RUN" -D "$work"
python3 "$ROOT/.github/scripts/wrf_continuacao.py" icon-env --product "$PRODUCT" --manifest "$work/icon-cache.env" > "$work/icon.env"
cat "$work/icon.env"

source "$ROOT/runners/pilot_rebuild/$PRODUCT/shared/ensure_eccodes_tools.sh"
for tool in grib_set grib_copy grib_count; do command -v "$tool" >/dev/null; done

set -a
WRF_PRODUCT_ID="$PRODUCT"
source "$ROOT/runners/pilot_rebuild/$PRODUCT/profile.env"
source "$work/icon.env"
ICON_CACHE_DIR="$OUT"
set +a
bash "$ROOT/runners/pilot_rebuild/$PRODUCT/icon/run_icon_wrf.sh"
ls -la "$OUT"
