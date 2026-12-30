#!/usr/bin/env bash
set -euo pipefail

# Confere as tabelas de execução do WRF no diretório de trabalho. A imagem
# ghcr.io/.../wrf-wps traz o run/ completo da versão compilada; este script só
# baixa o que faltar, da MESMA versão do WRF da imagem (WRF_VERSION_TAG).

RUN_DIR="${1:?WRF run directory required}"
mkdir -p "$RUN_DIR"

WRF_RELEASE="${WRF_RUNTIME_RELEASE:-${WRF_VERSION_TAG:-v4.8.0}}"
BASE="https://raw.githubusercontent.com/wrf-model/WRF/${WRF_RELEASE}/run"

# Tabelas lidas pela física do namelist dos produtos Sideral (Noah, sf_surface_physics=2).
# O Noah-MP só é usado com sf_surface_physics=4; na 4.8 a tabela dele é NoahmpTable.TBL. Arquivos que já
# existem são mantidos; só os ausentes são baixados.
REQUIRED=(
  VEGPARM.TBL
  LANDUSE.TBL
  GENPARM.TBL
  SOILPARM.TBL
  URBPARM.TBL
  RRTMG_LW_DATA
  RRTMG_SW_DATA
  CAM_ABS_DATA
  ozone.formatted
  ozone_lat.formatted
  ozone_plev.formatted
  aerosol.formatted
  aerosol_lat.formatted
  aerosol_lon.formatted
  aerosol_plev.formatted
)

# Cenários de gases de efeito estufa (CAM). Dependem de como o WRF foi compilado,
# então são opcionais: se existirem no run/, o RCP8.5 vira o arquivo genérico.
GHG_SCENARIOS=(
  CAMtr_volume_mixing_ratio.RCP4.5
  CAMtr_volume_mixing_ratio.RCP6
  CAMtr_volume_mixing_ratio.RCP8.5
  CAMtr_volume_mixing_ratio.A1B
  CAMtr_volume_mixing_ratio.A2
)

# Tabelas que já vêm na imagem (run/ completo, sem links). Usadas antes de qualquer download:
# o restart não copia o run/ da imagem e antes baixava as 20 tabelas do GitHub a cada segmento.
RUN_TEMPLATE="${WRF_RUN_TEMPLATE:-/comsoftware/wrf/WRF/run}"

fetch_file() {
  local name="$1"
  [[ -s "$RUN_DIR/$name" ]] && return 0
  if [[ -s "$RUN_TEMPLATE/$name" && "$(cd "$RUN_TEMPLATE" && pwd -P)" != "$(cd "$RUN_DIR" && pwd -P)" ]]; then
    cp -L "$RUN_TEMPLATE/$name" "$RUN_DIR/$name" && return 0
  fi
  echo "WRF runtime: baixando $name (${WRF_RELEASE})"
  curl -fL --retry 4 --retry-delay 2 --connect-timeout 20 --max-time 600 \
    -o "$RUN_DIR/$name" "$BASE/$name" || { rm -f "$RUN_DIR/$name"; return 1; }
  [[ -s "$RUN_DIR/$name" ]] || { rm -f "$RUN_DIR/$name"; return 1; }
}

for file in "${REQUIRED[@]}"; do
  fetch_file "$file" || { echo "WRF runtime: falta $file e o download falhou" >&2; exit 71; }
done
for file in "${GHG_SCENARIOS[@]}"; do
  fetch_file "$file" || echo "WRF runtime: $file indisponível nesta versão (opcional)"
done

# Mantém um arquivo real (não link) para execuções em Docker, se o cenário existir.
if [[ -s "$RUN_DIR/CAMtr_volume_mixing_ratio.RCP8.5" && ! -s "$RUN_DIR/CAMtr_volume_mixing_ratio" ]]; then
  cp -f "$RUN_DIR/CAMtr_volume_mixing_ratio.RCP8.5" "$RUN_DIR/CAMtr_volume_mixing_ratio"
fi

for file in "${REQUIRED[@]}"; do
  test -s "$RUN_DIR/$file" || { echo "WRF runtime: validação falhou para $file" >&2; exit 72; }
done
printf 'WRF runtime validado: %s tabelas obrigatórias (%s)\n' "${#REQUIRED[@]}" "$WRF_RELEASE"
