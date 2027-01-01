#!/usr/bin/env bash
set -euo pipefail

START_H="$1"
END_H="$2"
RESTART_DIR="$3"
ROOT="$GITHUB_WORKSPACE"
RUNNER_DIR="$ROOT/runners/pilot_rebuild/$WRF_PRODUCT_ID"
IMAGE="${SIDERAL_WRF_IMAGE:-ghcr.io/sideralmeteorologia/wrf-wps@sha256:aca94fdc9ced03d11defe4fdc905bf8856923d192b4653ff40343700d97d2bb3}"
WORK="$ROOT/$WRF_PRODUCT_ID"_restart_work
OUTPUT="$ROOT/$WRF_PRODUCT_ID"_segment_output
MPI_PROCS="$WRF_MPI_PROCS"
HIST="$WRF_HISTORY_INTERVAL_MINUTES"

(( START_H > 0 && END_H > START_H && START_H % 3 == 0 && END_H % 3 == 0 && END_H <= WRF_FORECAST_HOURS )) || {
  echo "Restart $WRF_PRODUCT_ID inválido: F$START_H-F$END_H" >&2
  exit 2
}
test -d "$RESTART_DIR" || { echo "Restart ausente: $RESTART_DIR" >&2; exit 3; }

RST_COUNT="$(find "$RESTART_DIR" -maxdepth 1 -type f -name 'wrfrst_d01_*' -size +0c | wc -l)"
(( RST_COUNT > 0 )) || { echo "Nenhum wrfrst $WRF_PRODUCT_ID válido em $RESTART_DIR" >&2; exit 4; }
test -s "$RESTART_DIR/wrfbdy_d01" || { echo "wrfbdy_d01 ausente/empty" >&2; exit 5; }
test -s "$RESTART_DIR/namelist.input" || { echo "namelist.input ausente" >&2; exit 6; }

rm -rf "$WORK" "$OUTPUT"
mkdir -p "$WORK/run" "$OUTPUT"
find "$RESTART_DIR" -maxdepth 1 -type f -name 'wrfrst_d01_*' -size +0c -exec cp -f {} "$WORK/run/" \;
cp -f "$RESTART_DIR/wrfbdy_d01" "$WORK/run/"
cp -f "$RESTART_DIR/namelist.input" "$WORK/run/namelist.input"

sed -i -E '/^[[:space:]]*ghg_input[[:space:]]*=/d' "$WORK/run/namelist.input"

python3 - "$WORK/run/namelist.input" "$START_H" "$END_H" "$HIST" <<'PY'
import datetime as dt, os, re, sys
p, start_h, end_h, hist = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
s = open(p, encoding='utf-8').read()
run_date = os.environ.get('RUN_DATE','')
run_cycle = os.environ.get('RUN_CYCLE','')
if not re.fullmatch(r'\d{8}', run_date) or run_cycle not in {'00','06','12','18'}:
    raise SystemExit(f'RUN_DATE/RUN_CYCLE invalidos: {run_date!r} {run_cycle!r}')
base = dt.datetime.strptime(run_date + run_cycle, '%Y%m%d%H')
start = base + dt.timedelta(hours=start_h)
end = base + dt.timedelta(hours=end_h)
pairs = {
 'start_year':start.year,'start_month':start.month,'start_day':start.day,'start_hour':start.hour,
 'end_year':end.year,'end_month':end.month,'end_day':end.day,'end_hour':end.hour,
 'run_days':0,'run_hours':end_h-start_h,'run_minutes':0,'run_seconds':0,
 'restart':'.true.','restart_interval':(end_h-start_h)*60,'override_restart_timers':'.true.','history_interval':hist,'nwp_diagnostics':1,
 'time_step':int(os.environ.get('WRF_TIME_STEP','24')),'time_step_fract_num':0,'time_step_fract_den':1,
}
if os.environ.get('WRF_ADAPTIVE_DT','1') == '1':
    dt0 = int(os.environ.get('WRF_TIME_STEP','24'))
    dx_km = max(1, int(os.environ.get('WRF_DX_METERS','4000')) // 1000)
    dtmax = max(dt0, int(os.environ.get('WRF_MAX_TIME_STEP', 8*dx_km)))
    dtmin = min(dt0, int(os.environ.get('WRF_MIN_TIME_STEP', 3*dx_km)))
    pairs.update({'use_adaptive_time_step':'.true.','step_to_output_time':'.true.','target_cfl':1.2,'target_hcfl':0.84,
                  'max_step_increase_pct':5,'starting_time_step':dt0,'max_time_step':dtmax,'min_time_step':dtmin,'adaptation_domain':1})
else:
    pairs['use_adaptive_time_step'] = '.false.'
for key, value in pairs.items():
    pat=rf'(?m)^\s*{re.escape(key)}\s*=.*$'
    rep=f' {key} = {value},'
    if re.search(pat,s):
        s=re.sub(pat,rep,s)
    elif key in {'restart','restart_interval','override_restart_timers','history_interval','nwp_diagnostics','run_days','run_hours','run_minutes','run_seconds','end_year','end_month','end_day','end_hour'}:
        s=s.replace('&time_control', '&time_control\n'+rep, 1)
    else:
        s=s.replace('&domains', '&domains\n'+rep, 1)
open(p,'w',encoding='utf-8').write(s)
expected=f"wrfrst_d01_{start:%Y-%m-%d_%H:%M:%S}"
expected_next=f"wrfrst_d01_{end:%Y-%m-%d_%H:%M:%S}"
open(os.path.join(os.path.dirname(p),'.expected_restart'),'w').write(expected+'\n')
open(os.path.join(os.path.dirname(p),'.expected_next_restart'),'w').write(expected_next+'\n')
print('WRF restart:', start.isoformat(), '->', end.isoformat(), 'dt='+os.environ.get('WRF_TIME_STEP','24')+' s')
PY

EXPECTED_RST="$(cat "$WORK/run/.expected_restart")"
test -s "$WORK/run/$EXPECTED_RST" || { echo "Restart exato nao encontrado: $EXPECTED_RST" >&2; exit 8; }
find "$WORK/run" -maxdepth 1 -type f -name 'wrfrst_d01_*' ! -name "$EXPECTED_RST" -delete
# HAILCAST: com passo adaptativo o relógio do esquema fica no wrfrst e não volta a zero no restart,
# e o HAILCAST nunca roda depois do primeiro segmento (detalhes em reset_hailcast_timer.py).
if [[ "${WRF_HAILCAST:-0}" == "1" ]]; then
  python3 "$RUNNER_DIR/shared/reset_hailcast_timer.py" "$WORK/run/$EXPECTED_RST" \
    || echo "::warning::Não deu para zerar o relógio do HAILCAST; o granizo HAILCAST sai zerado neste segmento"
fi

RUNTIME_HELPER="$RUNNER_DIR/shared/ensure_wrf_runtime.sh"
test -s "$RUNTIME_HELPER" || { echo "Runtime helper local ausente: $RUNTIME_HELPER" >&2; exit 12; }
chmod +x "$RUNTIME_HELPER"
docker run --rm --entrypoint /bin/bash -v "$WORK/run:/run" -v "$RUNTIME_HELPER:/ensure_runtime.sh:ro" "$IMAGE" -lc 'set -e; /bin/bash /ensure_runtime.sh /run'

for name in VEGPARM.TBL LANDUSE.TBL GENPARM.TBL SOILPARM.TBL URBPARM.TBL RRTMG_LW_DATA RRTMG_SW_DATA ozone.formatted ozone_lat.formatted ozone_plev.formatted aerosol.formatted aerosol_lat.formatted aerosol_plev.formatted; do
  test -s "$WORK/run/$name" || { echo "Tabela WRF ausente: $name" >&2; exit 12; }
done

WRFEXE="$(docker run --rm --entrypoint /bin/bash "$IMAGE" -lc "find / -type f -path '*/main/wrf.exe' -not -path '/proc/*' -not -path '/sys/*' -not -path '/dev/*' -print -quit 2>/dev/null || true")"
test -n "$WRFEXE"

set +e
if [[ "${WRF_EXTERNAL_MPI:-0}" == "1" ]]; then
  echo "WRF $WRF_PRODUCT_ID restart F$START_H-F$END_H em vários runners; restart=$EXPECTED_RST"
  bash "$RUNNER_DIR/shared/mpi_multi_run.sh" "$WORK/run" 2>&1 | tee "$WORK/run/rsl.out.restart"
  STATUS=${PIPESTATUS[0]}
  echo "WRF_MPI_EXIT_CODE=$STATUS" >> "$WORK/run/rsl.out.restart"
else
docker run --rm --entrypoint /bin/bash   -e OMPI_ALLOW_RUN_AS_ROOT=1 -e OMPI_ALLOW_RUN_AS_ROOT_CONFIRM=1   -e WRF_MPI_PROCS="$MPI_PROCS" -e WRF_PRODUCT_ID="$WRF_PRODUCT_ID" -e WRFEXE="$WRFEXE"   -e START_H="$START_H" -e END_H="$END_H"   -v "$WORK/run:/run" "$IMAGE" -lc '
    set -u
    cd /run
    rst="$(cat .expected_restart)"
    echo "WRF $WRF_PRODUCT_ID restart F$START_H-F$END_H; MPI=$WRF_MPI_PROCS; restart=$rst"
    mpirun --allow-run-as-root --oversubscribe --mca orte_base_help_aggregate 0       -np "$WRF_MPI_PROCS" "$WRFEXE" 2>&1 | tee /run/rsl.out.restart
    rc=${PIPESTATUS[0]}
    echo "WRF_MPI_EXIT_CODE=$rc" >> /run/rsl.out.restart
    exit "$rc"
  '
STATUS=$?
fi
set -e

cp -f "$WORK/run/rsl.out.restart" "$OUTPUT/" 2>/dev/null || true
cp -f "$WORK/run"/rsl.error.* "$OUTPUT/" 2>/dev/null || true
cp -f "$WORK/run"/rsl.out.* "$OUTPUT/" 2>/dev/null || true
cp -f "$WORK/run/namelist.input" "$OUTPUT/namelist.restart.input" 2>/dev/null || true

# WRF (RSL_LITE) writes CFL warnings and fatal errors to rsl.error.NNNN of the
# rank that hit them, not to mpirun stdout; print every rank on failure.
report_rsl_failure() {
  local f
  for f in "$WORK/run"/rsl.error.*; do
    [[ -f "$f" ]] || continue
    echo "===== $(basename "$f"): $(grep -ci 'cfl' "$f" || true) linhas com CFL =====" >&2
    grep -iE 'cfl|fatal|error|nan|sigsegv|forrtl' "$f" | head -n 40 >&2 || true
    tail -n 40 "$f" >&2 || true
  done
}

if (( STATUS != 0 )); then
  echo "WRF $WRF_PRODUCT_ID restart F$START_H-F$END_H falhou: $STATUS" >&2
  tail -n 240 "$WORK/run/rsl.out.restart" >&2 || true
  report_rsl_failure
  exit "$STATUS"
fi

grep -q "SUCCESS COMPLETE WRF" "$WORK/run/rsl.error.0000" || { echo "WRF restart terminou sem SUCCESS COMPLETE WRF" >&2; report_rsl_failure; exit 43; }
# Resumo de desempenho: passos integrados e custo médio por passo (para comparar dt fixo x adaptativo).
awk '/Timing for main/ {n++; for(i=1;i<=NF;i++) if($i=="elapsed") s+=$(i-1)} END {if(n) printf "WRF desempenho: %d passos, %.2f s/passo, %.1f min integrando\n", n, s/n, s/60}' "$WORK/run/rsl.error.0000" || true
EXPECTED_NEXT_RST="$(cat "$WORK/run/.expected_next_restart")"
test -s "$WORK/run/$EXPECTED_NEXT_RST" || { echo "Restart de saida esperado ausente: $EXPECTED_NEXT_RST" >&2; ls -lh "$WORK/run"/wrfrst_d01_* >&2 || true; exit 44; }
OUT_COUNT="$(find "$WORK/run" -maxdepth 1 -type f -name 'wrfout_d01_*' -size +0c | wc -l)"
RST_NEW_COUNT="$(find "$WORK/run" -maxdepth 1 -type f -name 'wrfrst_d01_*' ! -name "$EXPECTED_RST" -size +0c | wc -l)"
(( OUT_COUNT > 0 )) || { echo "Nenhum wrfout $WRF_PRODUCT_ID produzido" >&2; exit 41; }
(( RST_NEW_COUNT > 0 )) || { echo "Nenhum wrfrst $WRF_PRODUCT_ID produzido" >&2; exit 42; }

find "$WORK/run" -maxdepth 1 -type f -name 'wrfout_d01_*' -size +0c -exec cp -f {} "$OUTPUT/" \;
find "$WORK/run" -maxdepth 1 -type f -name 'wrfrst_d01_*' ! -name "$EXPECTED_RST" -size +0c -exec cp -f {} "$OUTPUT/" \;
cp -f "$WORK/run/wrfbdy_d01" "$OUTPUT/wrfbdy_d01"
echo "$WRF_PRODUCT_ID restart F$START_H-F$END_H concluido."
