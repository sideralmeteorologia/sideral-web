#!/usr/bin/env bash
# A grade do TSA pode passar dos 16 GB do runner no real.exe, e sem swap a máquina inteira cai.
# Só age no GitHub Actions (máquina descartável). Uso: ensure_swap.sh [GB]
set -uo pipefail
[[ "${GITHUB_ACTIONS:-}" == "true" ]] || exit 0
WANT="${1:-20}"
# Ferramentas de fábrica que o WRF não usa; liberam espaço para o swap e os produtos.
sudo rm -rf /usr/share/dotnet /usr/local/lib/android /opt/ghc /usr/local/.ghcup /usr/share/swift || true
free_gb() { echo $(( $(df --output=avail -k "$1" | tail -n 1) / 1024 / 1024 )); }
DIR=/
[[ -d /mnt ]] && (( $(free_gb /mnt) > $(free_gb /) )) && DIR=/mnt
# Deixa 25 GB livres no disco do trabalho; no /mnt, separado, bastam 2.
KEEP=25; [[ "$(df --output=source /mnt 2>/dev/null | tail -n 1)" != "$(df --output=source / | tail -n 1)" && "$DIR" == /mnt ]] && KEEP=2
SIZE=$(( $(free_gb "$DIR") - KEEP )); (( SIZE > WANT )) && SIZE=$WANT
if (( SIZE >= 2 )); then
  FILE="${DIR%/}/tsa-swapfile"
  if sudo fallocate -l "${SIZE}G" "$FILE" && sudo chmod 600 "$FILE" && sudo mkswap "$FILE" >/dev/null && sudo swapon "$FILE"; then
    sudo sysctl -q vm.swappiness=10 || true
  else
    echo "::warning::Não foi possível ligar o swap de ${SIZE} GB"
  fi
else
  echo "::warning::Pouco espaço em disco para criar swap"
fi
free -m; df -h / /mnt 2>/dev/null || true
