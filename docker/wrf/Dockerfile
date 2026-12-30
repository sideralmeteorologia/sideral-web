# syntax=docker/dockerfile:1.7
# WRF + WPS compilados para os runners WRF da Sideral (GitHub Actions).
# Substitui dtcenter/wps_wrf (WRF/WPS 4.3, parada desde 2022, compilada sem AVX2).
# Layout estável dentro da imagem: /comsoftware/wrf/WRF e /comsoftware/wrf/WPS.
ARG DEBIAN=bookworm-slim

FROM debian:${DEBIAN} AS build
ARG WRF_TAG=v4.8.0
ARG WPS_TAG=v4.7.0
# x86-64-v3 = AVX2/FMA; todos os runners hospedados do GitHub (AMD EPYC e Intel Xeon) têm.
ARG WRF_FCOPTIM="-O3 -ftree-vectorize -funroll-loops -march=x86-64-v3"
ARG JOBS=4
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
      build-essential cmake gfortran m4 csh tcsh perl file git curl ca-certificates \
      libopenmpi-dev openmpi-bin libnetcdf-dev libnetcdff-dev \
      libpng-dev zlib1g-dev \
 && rm -rf /var/lib/apt/lists/*

# JasPer 2.0 (JPEG2000 do GRIB2 do ICON). Debian 12 e Ubuntu 22.04 não têm mais o pacote,
# e o JasPer 3 quebra o ungrib do WPS, então compila-se a 2.0 daqui.
ARG JASPER_TAG=version-2.0.33
RUN git clone --depth 1 --branch "${JASPER_TAG}" https://github.com/jasper-software/jasper.git /tmp/jasper \
 && cmake -S /tmp/jasper -B /tmp/jasper/build -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr/local \
      -DCMAKE_INSTALL_LIBDIR=lib -DJAS_ENABLE_DOC=OFF -DJAS_ENABLE_PROGRAMS=OFF -DJAS_ENABLE_LIBJPEG=OFF \
      -DJAS_ENABLE_OPENGL=OFF -DALLOW_IN_SOURCE_BUILD=ON \
 && cmake --build /tmp/jasper/build -j 4 && cmake --install /tmp/jasper/build \
 && ldconfig && ls -l /usr/local/lib/libjasper* && rm -rf /tmp/jasper

# WRF espera $NETCDF/{include,lib} com C e Fortran juntos.
RUN mkdir -p /opt/netcdf \
 && ln -s /usr/include /opt/netcdf/include \
 && ln -s /usr/lib/x86_64-linux-gnu /opt/netcdf/lib \
 && ln -s /usr/bin /opt/netcdf/bin
# Sem $NETCDF/bin/nc-config o configure do WRF compila sem NetCDF-4 e os wrfout/wrfrst saem
# sem compressão (3-4x maiores que na imagem antiga).
ENV NETCDF=/opt/netcdf WRF_EM_CORE=1 WRF_NMM_CORE=0

WORKDIR /comsoftware/wrf
# A 4.8 usa submódulos git: precisa de clone recursivo (o "Source code" do GitHub não serve).
RUN git ls-remote --exit-code --tags https://github.com/wrf-model/WRF.git "refs/tags/${WRF_TAG}" \
 && git clone --depth 1 --branch "${WRF_TAG}" --recurse-submodules --shallow-submodules \
      https://github.com/wrf-model/WRF.git WRF \
 && git ls-remote --exit-code --tags https://github.com/wrf-model/WPS.git "refs/tags/${WPS_TAG}" \
 && git clone --depth 1 --branch "${WPS_TAG}" https://github.com/wrf-model/WPS.git WPS

# UH_SIGNED=1: UP_HELI_MAX guarda a helicidade 2-5 km de maior MÓDULO no intervalo, com o sinal.
# O original só guarda o maior valor positivo, e no Hemisfério Sul a rotação ciclônica é negativa:
# as supercélulas daqui nunca apareciam. Só muda o diagnóstico; a dinâmica do modelo não é tocada.
ARG UH_SIGNED=0
RUN if [ "${UH_SIGNED}" = "1" ]; then \
      f=WRF/dyn_em/module_diffusion_em.F; old='IF ( uh_smth .GT. up_heli_max(i,j) ) THEN'; \
      test "$(grep -cF "${old}" "$f")" = 1 || { echo "Trecho de UP_HELI_MAX não encontrado em $f"; exit 1; }; \
      sed -i 's/IF ( uh_smth \.GT\. up_heli_max(i,j) ) THEN/IF ( ABS(uh_smth) .GT. ABS(up_heli_max(i,j)) ) THEN/' "$f"; \
      grep -nF 'ABS(uh_smth) .GT. ABS(up_heli_max(i,j))' "$f"; \
    fi

# Escolhe a opção gfortran dmpar pelo texto do menu (a numeração muda entre versões).
RUN cd WRF \
 && opt="$( (./configure </dev/null 2>&1 || true) | grep 'GNU (gfortran/gcc)' | grep -oE '[0-9]+\.[[:space:]]+\(dmpar\)' | grep -oE '^[0-9]+' | head -n1 )" \
 && echo "WRF configure: opção dmpar gfortran = '${opt}'" && test -n "${opt}" \
 && printf '%s\n1\n' "${opt}" | ./configure \
 && sed -i -E "s|^FCOPTIM[[:space:]]*=.*|FCOPTIM = ${WRF_FCOPTIM}|" configure.wrf \
 && grep -nE '^(FCOPTIM|FCBASEOPTS|CFLAGS_LOCAL|DM_FC)' configure.wrf \
 && grep -nE 'NETCDF4|nc4|NETCDFPAR' configure.wrf | head -n 5 \
 && grep -qE -- '-DUSE_NETCDF4_FEATURES|-DNETCDF4' configure.wrf || { echo 'WRF configurado sem NetCDF-4 (sem compressão)'; exit 1; } \
 && ( ./compile -j "${JOBS}" em_real > compile.log 2>&1 || { tail -n 150 compile.log; exit 1; } ) \
 && ls -l main/wrf.exe main/real.exe

# WPS serial com GRIB2 (os scripts chamam geogrid/ungrib/metgrid sem mpirun).
RUN cd WPS \
 && export WRF_DIR=/comsoftware/wrf/WRF JASPERLIB=/usr/local/lib JASPERINC=/usr/local/include \
 && opt="$( (./configure </dev/null 2>&1 || true) | grep -E 'Linux x86_64, gfortran +\(serial\)' | awk '{gsub(/\./,"",$1); print $1}' | head -n1 )" \
 && echo "WPS configure: opção serial gfortran = '${opt}'" && test -n "${opt}" \
 && printf '%s\n' "${opt}" | ./configure \
 && ( ./compile > compile.log 2>&1 || { tail -n 150 compile.log; exit 1; } ) \
 && ls -l geogrid.exe ungrib.exe metgrid.exe \
 && find . -name '*.o' -delete

# Na 4.8 várias tabelas de run/ (ex.: MPTABLE.TBL do Noah-MP) são links para phys/, que não vai
# para a imagem final: troca cada link por uma cópia real e remove links de executáveis.
RUN cd /comsoftware/wrf/WRF/run \
 && for l in $(find . -maxdepth 1 -type l); do \
      case "$l" in \
        *.exe) rm -f "$l" ;; \
        *) t="$(readlink -f "$l")"; \
           if [ -f "$t" ]; then cp --remove-destination "$t" "$l"; else echo "link quebrado removido: $l"; rm -f "$l"; fi ;; \
      esac; \
    done \
 && echo "--- tabelas Noah-MP no código-fonte:" && find /comsoftware/wrf/WRF -iname 'MPTABLE*' -o -iname 'NoahmpTable*' | head \
 && for n in MPTABLE.TBL NoahmpTable.TBL; do \
      f="$(find /comsoftware/wrf/WRF/phys -name "$n" -print -quit)"; \
      if [ -n "$f" ] && [ ! -s "$n" ]; then cp "$f" "$n"; echo "copiado para run/: $n <- $f"; fi; \
    done \
 && test -s VEGPARM.TBL && test -s RRTMG_LW_DATA \
 && echo "run/: $(ls | wc -l) arquivos, $(find . -type l | wc -l) links; MPTABLE: $(ls MPTABLE.TBL 2>&1)"

FROM debian:${DEBIAN}
LABEL org.opencontainers.image.source="https://github.com/sideralmeteorologia/sideral-web" \
      org.opencontainers.image.description="WRF 4.8 + WPS 4.7 (gfortran dmpar, AVX2) para os runners Sideral"
ARG WRF_TAG=v4.8.0
ARG WPS_TAG=v4.7.0
ARG UH_SIGNED=0
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
      openmpi-bin libopenmpi3 libnetcdf19 libnetcdff7 libgfortran5 libgomp1 \
      libpng16-16 zlib1g netcdf-bin libeccodes-tools curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*
COPY --from=build /comsoftware/wrf/WRF/run /comsoftware/wrf/WRF/run
COPY --from=build /comsoftware/wrf/WRF/main/wrf.exe /comsoftware/wrf/WRF/main/real.exe /comsoftware/wrf/WRF/main/ndown.exe /comsoftware/wrf/WRF/main/
COPY --from=build /comsoftware/wrf/WPS /comsoftware/wrf/WPS
COPY --from=build /usr/local/lib/libjasper* /usr/local/lib/
RUN ldconfig
# Docker não libera ptrace/CMA: sem isto o OpenMPI 4.1 falha em mensagens grandes.
ENV WRF_UH_SIGNED=${UH_SIGNED} WRF_VERSION_TAG=${WRF_TAG} WPS_VERSION_TAG=${WPS_TAG} \
    OMPI_ALLOW_RUN_AS_ROOT=1 OMPI_ALLOW_RUN_AS_ROOT_CONFIRM=1 \
    OMPI_MCA_btl_vader_single_copy_mechanism=none
# Falha o build se faltar biblioteca em tempo de execução.
RUN set -e; for f in /comsoftware/wrf/WRF/main/wrf.exe /comsoftware/wrf/WRF/main/real.exe \
      /comsoftware/wrf/WPS/geogrid.exe /comsoftware/wrf/WPS/ungrib.exe /comsoftware/wrf/WPS/metgrid.exe; do \
      if ldd "$f" | grep 'not found'; then echo "biblioteca ausente em $f" >&2; exit 1; fi; done; \
    command -v mpirun ncdump grib_set grib_copy grib_count
WORKDIR /work
