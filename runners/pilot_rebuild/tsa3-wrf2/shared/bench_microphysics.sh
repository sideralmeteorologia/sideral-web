#!/usr/bin/env bash
# Compara, na MESMA máquina e com a grade do TSA, o custo de cada microfísica: roda real.exe +
# wrf.exe por WRF_BENCH_MINUTES minutos, com passo fixo, a partir dos met_em já prontos.
# Só mede. Uso: bench_microphysics.sh <WORK> <runtime_helper>
set -uo pipefail
WORK="${1:?WORK}"; RUNTIME_HELPER="${2:?runtime helper}"
MINUTES="${WRF_BENCH_MINUTES:-20}"
IMG="${SIDERAL_WRF_IMAGE:?}"
SUMMARY="${GITHUB_STEP_SUMMARY:-/dev/null}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CPU="$(lscpu | sed -n 's/^Model name:[[:space:]]*//p')"
echo "=== CUSTO: $CPU, $(nproc) vCPU, ${WRF_E_WE}x${WRF_E_SN}, ${MINUTES} min de previsão, dt=${WRF_TIME_STEP}s fixo ==="
{ echo "### Custo por microfísica (${WRF_E_WE}x${WRF_E_SN}, ${MINUTES} min, dt ${WRF_TIME_STEP}s, $CPU)"
  echo; echo "| Configuração | Resultado | Recursos |"; echo "|---|---|---|"; } >> "$SUMMARY"
FAILED=0

# nome | mp_physics | moist_adv_opt | scalar_adv_opt | hailcast
while IFS='|' read -r NAME MP MOIST SCALAR HAIL; do
  B="$WORK/bench_mp${MP}_adv${MOIST}${SCALAR}"
  sudo rm -rf "$B"; mkdir -p "$B"
  python3 - "$WORK/namelist.input" "$B/namelist.bench" "$MINUTES" "$MP" "$MOIST" "$SCALAR" "$HAIL" <<'PY'
import re, sys
src, dst, minutes, mp, moist, scalar, hail = sys.argv[1:]
s = open(src, encoding="utf-8").read()
def put(key, value, section):
    global s
    pat = rf"(?m)^\s*{re.escape(key)}\s*=.*$"
    s = re.sub(pat, f" {key}={value},", s) if re.search(pat, s) else s.replace(f"&{section}", f"&{section}\n {key}={value},", 1)
for k, v in {"run_days": 0, "run_hours": 0, "run_minutes": minutes, "run_seconds": 0,
             "history_interval": 100000, "restart_interval": 100000, "restart": ".false."}.items():
    put(k, v, "time_control")
put("use_adaptive_time_step", ".false.", "domains")
put("mp_physics", mp, "physics"); put("hailcast_opt", hail, "physics")
put("moist_adv_opt", moist, "dynamics"); put("scalar_adv_opt", scalar, "dynamics")
if mp != "18":
    s = re.sub(r"(?m)^\s*nssl_\w+\s*=.*\n", "", s)
open(dst, "w", encoding="utf-8").write(s)
PY
  bash "$HERE/resource_watch.sh" "$B.recursos" 5 >/dev/null & WATCH=$!
  docker run --rm --entrypoint /bin/bash -e OMPI_ALLOW_RUN_AS_ROOT=1 -e OMPI_ALLOW_RUN_AS_ROOT_CONFIRM=1 \
    -v "$WORK:/src:ro" -v "$B:/bench" -v "$RUNTIME_HELPER:/ensure_runtime.sh:ro" "$IMG" -lc '
set -u
cd /bench
cp -a /comsoftware/wrf/WRF/run/. . 2>/dev/null
rm -f *.exe
cp -f namelist.bench namelist.input
ln -sf /src/met_em.d01.*.nc .
/bin/bash /ensure_runtime.sh /bench >/dev/null || { echo "tabelas do WRF ausentes" > resultado.txt; exit 0; }
mpirun --allow-run-as-root --oversubscribe --bind-to none -np 4 /comsoftware/wrf/WRF/main/real.exe >/dev/null 2>&1
grep -q "SUCCESS COMPLETE REAL" rsl.error.0000 || { echo "real.exe falhou" > resultado.txt; tail -n 30 rsl.error.0000; exit 0; }
mpirun --allow-run-as-root --oversubscribe --bind-to none -np 4 /comsoftware/wrf/WRF/main/wrf.exe >/dev/null 2>&1
STATUS=$?
grep -q "SUCCESS COMPLETE WRF" rsl.error.0000 || { echo "wrf.exe falhou (saída $STATUS)" > resultado.txt; tail -n 40 rsl.error.0000; exit 0; }
awk "/Timing for main/ {n++; for(i=1;i<=NF;i++) if(\$i==\"elapsed\") s+=\$(i-1)} END {printf \"%d passos, %.2f s/passo\\n\", n, s/n}" rsl.error.0000 > resultado.txt
' </dev/null
  kill "$WATCH" 2>/dev/null; wait "$WATCH" 2>/dev/null
  RESULT="$(cat "$B/resultado.txt" 2>/dev/null || echo 'sem resultado (contêiner encerrado)')"
  USE="$(cat "$B.recursos" 2>/dev/null || true)"
  [[ "$RESULT" == *s/passo* ]] || FAILED=1
  echo "CUSTO $NAME: $RESULT; $USE"
  echo "| $NAME | $RESULT | $USE |" >> "$SUMMARY"
  sudo rm -rf "$B"
done <<'CASES'
Thompson (como os outros WRF)|8|1|1|0
NSSL 2-moment, advecção padrão|18|1|1|1
NSSL 2-moment, advecção WENO (TSA)|18|4|3|1
CASES
echo "=== CUSTO concluído ==="
exit "$FAILED"
