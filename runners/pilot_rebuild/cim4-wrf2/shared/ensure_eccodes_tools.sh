#!/usr/bin/env bash
# Resilient ecCodes bootstrap for GitHub-hosted Ubuntu runners.
# Source this file before using grib_set/grib_copy/grib_count.
set -Eeuo pipefail

sideral_ensure_eccodes_tools() {
  local tool mirror source_file backup_dir wrapper_dir image
  local apt_mirror_list="/etc/apt/apt-mirrors.txt"
  local apt_mirror_backup=""
  local had_apt_mirror_list=0
  local -a tools=(grib_set grib_copy grib_count)
  local -a sources=()
  local -A backups=()

  _sideral_tools_ready() {
    local t
    for t in "${tools[@]}"; do command -v "$t" >/dev/null 2>&1 || return 1; done
    return 0
  }

  if _sideral_tools_ready; then
    echo "ecCodes CLI já disponível no runner."
    return 0
  fi

  export DEBIAN_FRONTEND=noninteractive
  backup_dir="$(mktemp -d)"
  mapfile -t sources < <(find /etc/apt -maxdepth 2 -type f \( -name '*.list' -o -name '*.sources' \) -print 2>/dev/null | sort)
  for source_file in "${sources[@]}"; do
    local backup
    backup="$backup_dir/$(printf '%s' "$source_file" | sed 's#/#_#g')"
    sudo cp -f "$source_file" "$backup"
    backups["$source_file"]="$backup"
  done
  if sudo test -f "$apt_mirror_list"; then
    apt_mirror_backup="$backup_dir/apt-mirrors.txt"
    sudo cp -f "$apt_mirror_list" "$apt_mirror_backup"
    had_apt_mirror_list=1
  fi

  _sideral_restore_sources() {
    for source_file in "${sources[@]}"; do
      if [[ -n "${backups[$source_file]:-}" && -f "${backups[$source_file]}" ]]; then
        sudo cp -f "${backups[$source_file]}" "$source_file"
      fi
    done
    if (( had_apt_mirror_list == 1 )); then
      sudo cp -f "$apt_mirror_backup" "$apt_mirror_list"
    else
      sudo rm -f "$apt_mirror_list"
    fi
  }

  _sideral_set_mirrorlist() {
    local primary="${1:?primary mirror required}"
    local secondary="${2:?secondary mirror required}"
    # GitHub runner images route Ubuntu repositories through
    # mirror+file:/etc/apt/apt-mirrors.txt. Rewrite that actual list, not just
    # the .sources URI, so apt cannot remain pinned to the unhealthy Azure entry.
    printf '%s\tpriority:1\n%s\tpriority:2\n' "${primary%/}/" "${secondary%/}/" |
      sudo tee "$apt_mirror_list" >/dev/null
    # Also support runner images that still use direct Ubuntu archive URLs.
    # Only *.ubuntu.com hosts are rewritten: third-party repositories such as
    # https://packages.microsoft.com/ubuntu/22.04/prod also contain "/ubuntu/"
    # and, once pointed at an Ubuntu mirror, 404 and abort apt-get update.
    for source_file in "${sources[@]}"; do
      sudo sed -E -i "s#https?://([A-Za-z0-9-]+\.)*ubuntu\.com/ubuntu/?#${primary%/}/#g" "$source_file"
    done
  }

  _sideral_try_apt() {
    local rc=0
    sudo timeout --signal=TERM --kill-after=10s 180s apt-get update \
      -o Acquire::Retries=1 \
      -o Acquire::http::Timeout=20 \
      -o Acquire::https::Timeout=20 \
      -o Acquire::ForceIPv4=true \
      -o Acquire::Queue-Mode=access || rc=$?
    if (( rc == 124 || rc == 137 )); then
      echo "apt-get update excedeu o tempo limite (rc=$rc)." >&2
      return "$rc"
    elif (( rc != 0 )); then
      # A failing third-party repository makes apt-get update exit non-zero
      # even when the Ubuntu indexes were refreshed; let install decide.
      echo "apt-get update terminou com rc=$rc; tentando instalar com os índices obtidos." >&2
    fi
    sudo timeout --signal=TERM --kill-after=10s 480s apt-get install -y --no-install-recommends \
      -o Acquire::Retries=1 \
      -o Acquire::http::Timeout=20 \
      -o Acquire::https::Timeout=20 \
      -o Acquire::ForceIPv4=true \
      libeccodes-tools
  }

  _sideral_try_pip() {
    local py prefix bin_dir lib_path t
    py="$(command -v python3 || true)"
    [[ -n "$py" ]] || return 1
    prefix="${RUNNER_TEMP:-/tmp}/sideral-eccodeslib"
    echo "apt indisponível; instalando ecCodes CLI pelo wheel eccodeslib (PyPI)."
    rm -rf "$prefix"
    timeout --signal=TERM --kill-after=10s 300s "$py" -m pip install \
      --disable-pip-version-check --no-input --quiet --only-binary=:all: \
      --target "$prefix/site" eccodeslib || return 1
    bin_dir="$prefix/bin"
    lib_path="$prefix/site/eccodeslib/lib64:$prefix/site/eccodeslib/lib:$prefix/site/eckitlib/lib64:$prefix/site/eckitlib/lib"
    mkdir -p "$bin_dir"
    for t in "${tools[@]}"; do
      [[ -x "$prefix/site/eccodeslib/bin/$t" ]] || { echo "eccodeslib sem $t" >&2; return 1; }
      cat > "$bin_dir/$t" <<EOF
#!/usr/bin/env bash
export LD_LIBRARY_PATH="$lib_path\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}"
exec "$prefix/site/eccodeslib/bin/$t" "\$@"
EOF
      chmod +x "$bin_dir/$t"
      "$bin_dir/$t" -V >/dev/null 2>&1 || { echo "eccodeslib: $t não executa neste runner" >&2; return 1; }
    done
    export PATH="$bin_dir:$PATH"
    [[ -n "${GITHUB_PATH:-}" ]] && printf '%s\n' "$bin_dir" >> "$GITHUB_PATH"
    echo "ecCodes CLI disponível via eccodeslib: $("$bin_dir/grib_set" -V 2>&1 | tr -s '\n' ' ')"
    return 0
  }

  echo "ecCodes ausente; tentando o espelho Ubuntu padrão com timeout limitado."
  if _sideral_try_apt; then
    _sideral_restore_sources
    rm -rf "$backup_dir"
    _sideral_tools_ready || { echo "Pacotes instalados, mas ecCodes CLI incompleto." >&2; return 11; }
    return 0
  fi

  # Princeton first; Kernel.org is the independent secondary mirror.
  # Invert their priority on the next attempt to avoid depending on either.
  for mirror in "https://mirror.math.princeton.edu/pub/ubuntu" "https://mirrors.edge.kernel.org/ubuntu"; do
    _sideral_restore_sources
    echo "Espelho padrão indisponível; prioridade apt passa para $mirror"
    if [[ "$mirror" == "https://mirror.math.princeton.edu/pub/ubuntu" ]]; then
      _sideral_set_mirrorlist "$mirror" "https://mirrors.edge.kernel.org/ubuntu"
    else
      _sideral_set_mirrorlist "$mirror" "https://mirror.math.princeton.edu/pub/ubuntu"
    fi
    if _sideral_try_apt; then
      _sideral_restore_sources
      rm -rf "$backup_dir"
      _sideral_tools_ready || { echo "Pacotes instalados, mas ecCodes CLI incompleto." >&2; return 12; }
      return 0
    fi
  done

  _sideral_restore_sources
  rm -rf "$backup_dir"

  # PyPI fallback: ECMWF's eccodeslib wheel ships grib_set/grib_copy/grib_count
  # with its own libraries, so it does not depend on any Ubuntu mirror.
  if _sideral_try_pip; then
    return 0
  fi

  # Last resort for WRF jobs that already use the official DTC WPS/WRF container.
  image="${SIDERAL_WRF_IMAGE:-ghcr.io/sideralmeteorologia/wrf-wps@sha256:aca94fdc9ced03d11defe4fdc905bf8856923d192b4653ff40343700d97d2bb3}"
  if command -v docker >/dev/null 2>&1; then
    echo "apt indisponível; verificando ecCodes dentro da imagem WRF: $image"
    if docker pull "$image" && docker run --rm --entrypoint sh "$image" -c 'command -v grib_set && command -v grib_copy && command -v grib_count' >/dev/null 2>&1; then
      wrapper_dir="${RUNNER_TEMP:-/tmp}/sideral-eccodes-bin"
      mkdir -p "$wrapper_dir"
      for tool in "${tools[@]}"; do
        cat > "$wrapper_dir/$tool" <<EOF
#!/usr/bin/env bash
set -Eeuo pipefail
exec docker run --rm --entrypoint "$tool" -v "\${PWD}:\${PWD}" -w "\${PWD}" "$image" "\$@"
EOF
        chmod +x "$wrapper_dir/$tool"
      done
      export PATH="$wrapper_dir:$PATH"
      [[ -n "${GITHUB_PATH:-}" ]] && printf '%s\n' "$wrapper_dir" >> "$GITHUB_PATH"
      echo "ecCodes CLI será executado pelo container WRF; paths do workspace permanecem montados."
      return 0
    fi
  fi

  echo "ERRO: não foi possível obter ecCodes via apt (incluindo espelhos alternativos) nem via container WRF." >&2
  return 20
}

sideral_ensure_eccodes_tools
