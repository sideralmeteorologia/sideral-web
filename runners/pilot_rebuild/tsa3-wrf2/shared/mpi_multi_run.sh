#!/usr/bin/env bash
# Roda o wrf.exe com MPI espalhado por vários runners ligados pela rede do Tailscale.
# Cada runner do grupo tem um contêiner "mpinode" da imagem do WRF com sshd na porta 2222 e a
# mesma pasta do workspace montada no mesmo caminho (tsa-segmento-multi.yml prepara isso).
# Uso: mpi_multi_run.sh <pasta de execução no host>
#   MPI_HOSTS="ip:4,ip:4,...": este runner primeiro (processo 0 = leitura e escrita dos arquivos).
set -uo pipefail
RUN="${1:?pasta de execução}"
: "${MPI_HOSTS:?MPI_HOSTS vazio}"
N="$(echo "$MPI_HOSTS" | tr ',' '\n' | grep -c .)"
NP=$(( 4 * N ))
dx() { docker exec -w "$RUN" mpinode bash -lc "$1"; }

# Cada runner fica com uma faixa inteira do domínio (4 processos em x, N faixas em y): as trocas
# de borda pela rede são só entre runners vizinhos, na ordem de MPI_HOSTS.
dx "awk -v n=$N '/^[[:space:]]*nproc_[xyXY][[:space:]]*=/{next} {print} /^[[:space:]]*&domains/{print \" nproc_x=4,\"; print \" nproc_y=\" n \",\"}' namelist.input > namelist.mpi && mv -f namelist.mpi namelist.input" \
  || { echo "namelist.input ausente em $RUN" >&2; exit 71; }

# Mesma pasta nos outros runners (sem as saídas, os met_em e os rsl antigos), em paralelo.
pids=()
for ip in $(echo "$MPI_HOSTS" | tr ',' '\n' | cut -d: -f1 | tail -n +2); do
  dx "tar -C '$RUN' -cf - --exclude='rsl.*' --exclude='wrfout_*' --exclude='met_em.*' . | ssh $ip 'rm -rf \"$RUN\" && mkdir -p \"$RUN\" && tar -C \"$RUN\" -xf -'" &
  pids+=($!)
done
for p in "${pids[@]}"; do wait "$p" || { echo "Cópia da pasta de execução para um runner do grupo falhou" >&2; exit 72; }; done
rm -f "$RUN"/rsl.* 2>/dev/null || dx "rm -f rsl.*"

echo "WRF em $N runners ($NP processos, nproc_x=4, nproc_y=$N): $MPI_HOSTS"
dx "mpirun --allow-run-as-root --oversubscribe --bind-to none --mca orte_base_help_aggregate 0 \
    -np $NP --host $MPI_HOSTS --map-by slot \
    --mca plm_rsh_agent ssh --mca btl self,vader,tcp \
    --mca btl_tcp_if_include tailscale0 --mca oob_tcp_if_include tailscale0 \
    -x OMPI_MCA_btl_vader_single_copy_mechanism -x PATH -x LD_LIBRARY_PATH \
    -wdir '$RUN' /comsoftware/wrf/WRF/main/wrf.exe"
