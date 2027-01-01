#!/usr/bin/env bash
# Mede o TSA WRF (mesma grade, mesma física) em 1, 2 e 4 runners ligados pelo Tailscale.
# Roda no runner 0, dentro do contêiner "mpinode" (sshd na porta 2222 em todos os nós).
# Uso: bench_multinode.sh <WORK com met_em e namelist.input> <runtime_helper>
set -uo pipefail
WORK="${1:?WORK}"; RUNTIME_HELPER="${2:?runtime helper}"
MINUTES="${WRF_BENCH_MINUTES:-15}"
D="${MPI_BENCH_DIR:?}"; B="$D/run"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RDV="python3 $GITHUB_WORKSPACE/.github/scripts/mpi_multi/rdv.py"
SUMMARY="${GITHUB_STEP_SUMMARY:-/dev/null}"
RESULTS="$D/resultados.txt"; : > "$RESULTS"

sudo rm -rf "$B"; mkdir -p "$B"
python3 - "$WORK/namelist.input" "$B/namelist.base" "$MINUTES" <<'PY'
import re, sys
src, dst, minutes = sys.argv[1:]
s = open(src, encoding="utf-8").read()
def put(key, value, section):
    global s
    pat = rf"(?m)^\s*{re.escape(key)}\s*=.*$"
    s = re.sub(pat, f" {key}={value},", s) if re.search(pat, s) else s.replace(f"&{section}", f"&{section}\n {key}={value},", 1)
for k, v in {"run_days": 0, "run_hours": 0, "run_minutes": minutes, "run_seconds": 0,
             "history_interval": 100000, "restart_interval": 100000, "restart": ".false."}.items():
    put(k, v, "time_control")
put("use_adaptive_time_step", ".false.", "domains")
open(dst, "w", encoding="utf-8").write(s)
PY
cp -f "$RUNTIME_HELPER" "$D/ensure_runtime.sh"

dx() { docker exec -w "$B" mpinode bash -lc "$1"; }
set_decomp() {  # $1 nproc_x  $2 nproc_y  (-1 -1 = o WRF escolhe)
  python3 - "$B/namelist.base" "$B/namelist.input" "$1" "$2" <<'PY'
import re, sys
src, dst, nx, ny = sys.argv[1:]
s = open(src, encoding="utf-8").read()
s = re.sub(r"(?m)^\s*nproc_[xy]\s*=.*\n", "", s)
s = s.replace("&domains", f"&domains\n nproc_x={nx},\n nproc_y={ny},", 1)
open(dst, "w", encoding="utf-8").write(s)
PY
}
timing() { awk '/Timing for main/ {n++; for(i=1;i<=NF;i++) if($i=="elapsed") s+=$(i-1)} END {if(n) printf "%d passos, %.2f s/passo", n, s/n; else printf "sem passos"}' "$B/rsl.error.0000"; }

echo "=== preparando o caso (real.exe, 4 processos locais) ==="
dx "cp -a /comsoftware/wrf/WRF/run/. . && chmod a+rwx $B && rm -f *.exe namelist.input && ln -sf $WORK/met_em.d01.*.nc . && bash $D/ensure_runtime.sh $B >/dev/null" \
  || { echo "::error::tabelas do WRF ausentes"; exit 1; }
set_decomp -1 -1
dx "mpirun --allow-run-as-root --oversubscribe --bind-to none -np 4 /comsoftware/wrf/WRF/main/real.exe > $D/real.log 2>&1; grep -c 'SUCCESS COMPLETE REAL' rsl.error.0000" \
  || { echo "::error::real.exe falhou"; tail -n 40 "$D/real.log"; tail -n 40 "$B/rsl.error.0000"; exit 1; }
rm -f "$B"/met_em.d01.*.nc "$B"/rsl.*

run_case() {  # nome | processos | nproc_x | nproc_y | hosts
  local name="$1" np="$2" nx="$3" ny="$4" hosts="$5"
  set_decomp "$nx" "$ny"
  rm -f "$B"/rsl.*
  echo "=== $name: $np processos, nproc_x=$nx nproc_y=$ny, hosts=$hosts ==="
  local t0=$(date +%s)
  if [[ "$hosts" == local ]]; then
    dx "mpirun --allow-run-as-root --oversubscribe --bind-to none -np $np /comsoftware/wrf/WRF/main/wrf.exe > $D/mpirun-$np.log 2>&1"
  else
    # envia o caso para os outros nós (mesmo caminho em todos)
    for ip in $(echo "$hosts" | tr ',' '\n' | cut -d: -f1 | grep -vx "$MY_TAILNET_IP"); do
      dx "tar -C $B -cf - --exclude='rsl.*' . | ssh $ip 'mkdir -p $B && rm -f $B/rsl.* && tar -C $B -xf -'" || echo "::warning::cópia para $ip falhou"
    done
    dx "mpirun --allow-run-as-root --oversubscribe --bind-to none -np $np --host $hosts --map-by slot \
        --mca plm_rsh_agent ssh --mca btl self,vader,tcp \
        --mca btl_tcp_if_include tailscale0 --mca oob_tcp_if_include tailscale0 \
        -x OMPI_MCA_btl_vader_single_copy_mechanism -x PATH -x LD_LIBRARY_PATH \
        -wdir $B /comsoftware/wrf/WRF/main/wrf.exe > $D/mpirun-$np.log 2>&1" || true
  fi
  local wall=$(( $(date +%s) - t0 ))
  local first="${hosts%%:*}"
  if [[ "$hosts" != local && "$first" != "$MY_TAILNET_IP" ]]; then   # o processo 0 rodou em outro nó
    dx "ssh $first cat $B/rsl.error.0000" > "$B/rsl.error.0000" 2>/dev/null || true
  fi
  local ok="falhou"; grep -q "SUCCESS COMPLETE WRF" "$B/rsl.error.0000" 2>/dev/null && ok="ok"
  local line="$name: $(timing) ($ok; ${wall} s de relógio)"
  echo "RESULTADO $line" | tee -a "$RESULTS"
  [[ "$ok" == ok ]] || { tail -n 30 "$B/rsl.error.0000" 2>/dev/null; tail -n 30 "$D/mpirun-$np.log" 2>/dev/null; }
}

run_case "1 runner (4 processos, como hoje)" 4 -1 -1 local

echo "=== medindo latências entre todos os nós ==="
python3 "$HERE/latency.py" || true
WAITS=(); for ((i=0; i<NODES; i++)); do WAITS+=("ready$i.json" "lat$i.json"); done
$RDV wait "${WAITS[@]}" --timeout 2400 || echo "::warning::nem todos os nós mediram latência; sigo com o que tenho"
python3 "$HERE/choose.py" > "$D/grupos.txt" 2> "$D/lat.txt"; cat "$D/lat.txt" "$D/grupos.txt"
PAR="$(awk '$1=="par"{print $2}' "$D/grupos.txt")"; C3="$(awk '$1=="cadeia3"{print $2}' "$D/grupos.txt")"; C4="$(awk '$1=="cadeia4"{print $2}' "$D/grupos.txt")"
hostlist() { echo "$1" | tr ',' '\n' | sed 's/$/:4/' | paste -sd, -; }

run_case "2 runners, melhor par ($(awk '$1=="par"{print $3" ms, "$4}' "$D/grupos.txt"))" 8 4 2 "$(hostlist "$PAR")"
run_case "3 runners, melhor cadeia ($(awk '$1=="cadeia3"{print $3" ms, "$4}' "$D/grupos.txt"))" 12 4 3 "$(hostlist "$C3")"
run_case "4 runners, melhor cadeia ($(awk '$1=="cadeia4"{print $3" ms, "$4}' "$D/grupos.txt"))" 16 4 4 "$(hostlist "$C4")"

{ echo "### TSA WRF em vários runners (${WRF_E_WE}x${WRF_E_SN}, ${MINUTES} min, dt ${WRF_TIME_STEP}s fixo, NSSL+WENO+HAILCAST)"; echo
  sed 's/^/- /' "$RESULTS"; echo; echo '```'; cat "$D/lat.txt" "$D/grupos.txt"; echo '```'; } >> "$SUMMARY"
cat "$RESULTS"
