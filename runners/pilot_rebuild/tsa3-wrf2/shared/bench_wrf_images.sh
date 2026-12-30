#!/usr/bin/env bash
# Benchmark na MESMA máquina: roda real.exe + wrf.exe de cada imagem em WRF_BENCH_IMAGES
# sobre os met_em deste segmento, por WRF_BENCH_MINUTES minutos, com dt fixo e gwd_opt=0
# (as duas versões leem os mesmos campos). "atual" = $SIDERAL_WRF_IMAGE.
# Só mede; não altera nada do segmento. Uso: bench_wrf_images.sh <WORK> <runtime_helper>
set -uo pipefail
WORK="${1:?WORK}"; RUNTIME_HELPER="${2:?runtime helper}"
MINUTES="${WRF_BENCH_MINUTES:-20}"
NP="${WRF_BENCH_MPI_PROCS:-4}"
echo "=== BENCH: $(lscpu | sed -n 's/^Model name:[[:space:]]*//p'), $(nproc) vCPU, ${MINUTES} min de previsão, dt=${WRF_TIME_STEP}s fixo ==="

for IMG in ${WRF_BENCH_IMAGES:-}; do
  [[ "$IMG" == "atual" ]] && IMG="${SIDERAL_WRF_IMAGE:?}"
  TAG="$(printf '%s' "$IMG" | md5sum | cut -c1-8)"
  B="$WORK/bench_$TAG"
  sudo rm -rf "$B" 2>/dev/null || rm -rf "$B"
  mkdir -p "$B"
  python3 - "$WORK/namelist.input" "$B/namelist.bench" "$MINUTES" <<'PY'
import re, sys
src, dst, minutes = sys.argv[1], sys.argv[2], int(sys.argv[3])
s = open(src, encoding='utf-8').read()
def put(key, value, section):
    global s
    pat = rf'(?m)^\s*{re.escape(key)}\s*=.*$'
    if re.search(pat, s):
        s = re.sub(pat, f' {key}={value},', s)
    else:
        s = s.replace(f'&{section}', f'&{section}\n {key}={value},', 1)
for k, v in {'run_days': 0, 'run_hours': 0, 'run_minutes': minutes, 'run_seconds': 0,
             'history_interval': 100000, 'restart_interval': 100000, 'restart': '.false.'}.items():
    put(k, v, 'time_control')
put('use_adaptive_time_step', '.false.', 'domains')
put('gwd_opt', 0, 'dynamics')
open(dst, 'w', encoding='utf-8').write(s)
PY
  docker pull -q "$IMG" >/dev/null || { echo "BENCH $IMG: pull falhou"; continue; }
  docker run --rm --entrypoint /bin/bash -e OMPI_ALLOW_RUN_AS_ROOT=1 -e OMPI_ALLOW_RUN_AS_ROOT_CONFIRM=1 \
    -e OMPI_MCA_btl_vader_single_copy_mechanism=none -e NP="$NP" -e IMG="$IMG" \
    -v "$WORK:/src:ro" -v "$B:/bench" -v "$RUNTIME_HELPER:/ensure_runtime.sh:ro" "$IMG" -lc '
set -u
WRFEXE="$(find / -type f -path "*/main/wrf.exe" -not -path "/proc/*" -not -path "/sys/*" -print -quit 2>/dev/null)"
ROOT="$(dirname "$(dirname "$WRFEXE")")"
REL="${WRF_VERSION_TAG:-v$(basename "$ROOT" | sed "s/^WRF-//")}"
cd /bench
cp -a "$ROOT/run/." . 2>/dev/null
rm -f *.exe
cp -f namelist.bench namelist.input
ln -sf /src/met_em.d01.*.nc .
WRF_RUNTIME_RELEASE="$REL" bash /ensure_runtime.sh /bench >/dev/null || { echo "BENCH $IMG: tabelas ausentes"; exit 0; }
mpirun --allow-run-as-root --oversubscribe --bind-to none -np "$NP" "$ROOT/main/real.exe" >/dev/null 2>&1
grep -q "SUCCESS COMPLETE REAL" rsl.error.0000 || { echo "BENCH $IMG ($REL): real.exe falhou"; tail -n 15 rsl.error.0000; exit 0; }
T0=$(date +%s)
mpirun --allow-run-as-root --oversubscribe --bind-to none -np "$NP" "$ROOT/main/wrf.exe" >/dev/null 2>&1
T1=$(date +%s)
grep -q "SUCCESS COMPLETE WRF" rsl.error.0000 || { echo "BENCH $IMG ($REL): wrf.exe falhou"; tail -n 15 rsl.error.0000; exit 0; }
awk -v rel="$REL" -v wall=$((T1-T0)) "/Timing for main/ {n++; for(i=1;i<=NF;i++) if(\$i==\"elapsed\") s+=\$(i-1)} END {printf \"BENCH WRF %s: %d passos, %.2f s/passo, wrf.exe %d s no total\\n\", rel, n, s/n, wall}" rsl.error.0000
'
  sudo rm -rf "$B" 2>/dev/null || true
done
echo "=== BENCH concluído ==="
