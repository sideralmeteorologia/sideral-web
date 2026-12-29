#!/usr/bin/env bash
# Anota o pico de memória e o menor espaço em disco da máquina enquanto o segmento roda.
# Uso: resource_watch.sh <arquivo> [segundos]  (termina com kill; o arquivo tem sempre o último valor)
set -u
OUT="${1:?arquivo}"; STEP="${2:-15}"
peak=0; swap=0; disk=999999; told=0
while true; do
  read -r used sw < <(awk '/^MemTotal/{t=$2} /^MemAvailable/{a=$2} /^SwapTotal/{s=$2} /^SwapFree/{f=$2} END{print int((t-a)/1024), int((s-f)/1024)}' /proc/meminfo)
  free=$(( $(df --output=avail -k "${GITHUB_WORKSPACE:-.}" | tail -n 1) / 1024 / 1024 ))
  (( used > peak )) && peak=$used
  (( sw > swap )) && swap=$sw
  (( free < disk )) && disk=$free
  printf 'pico de memória %d MB, swap máximo %d MB, menor espaço livre %d GB (total %d MB de RAM)\n' \
    "$peak" "$swap" "$disk" "$(awk '/^MemTotal/{print int($2/1024)}' /proc/meminfo)" > "$OUT.tmp" && mv -f "$OUT.tmp" "$OUT"
  # No log ao vivo a cada 1 GB a mais: se a máquina cair por falta de memória, o último valor fica.
  if (( used + sw >= told + 1024 )); then told=$(( used + sw )); echo "[memória] $(date -u +%H:%M:%S) $used MB de RAM + $sw MB de swap"; fi
  sleep "$STEP"
done
