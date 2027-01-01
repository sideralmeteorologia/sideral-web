#!/usr/bin/env bash
set -euo pipefail

: "$SOURCE_MODEL"
[[ "$SOURCE_MODEL" == "icon" ]] || { echo "$WRF_PRODUCT_ID aceita somente ICON como fonte atmosférica" >&2; exit 2; }
: "$RUN_DATE"
: "$RUN_CYCLE"
: "$WRF_START_HOUR"
: "$WRF_END_HOUR"
: "$SOURCE_DIR"
: "$SOURCE_VTABLE"
: "${WRF_BOUNDARY_END_HOUR:-$WRF_END_HOUR}"

IMAGE="${SIDERAL_WRF_IMAGE:-ghcr.io/sideralmeteorologia/wrf-wps@sha256:aca94fdc9ced03d11defe4fdc905bf8856923d192b4653ff40343700d97d2bb3}"
ROOT="$GITHUB_WORKSPACE"
RUNNER_DIR="$ROOT/runners/pilot_rebuild/$WRF_PRODUCT_ID"
WORK="$ROOT/wrf_work"
DIAG="$ROOT/$WRF_PRODUCT_ID"_diagnostics
HOST_UID="$(id -u)"
BOUNDARY_END_HOUR="${WRF_BOUNDARY_END_HOUR:-$WRF_END_HOUR}"
(( BOUNDARY_END_HOUR >= WRF_END_HOUR && BOUNDARY_END_HOUR % 3 == 0 && BOUNDARY_END_HOUR <= WRF_FORECAST_HOURS )) || { echo "Horizonte LBC $WRF_PRODUCT_ID inválido: F$BOUNDARY_END_HOUR (segmento termina em F$WRF_END_HOUR)" >&2; exit 9; }

mkdir -p "$WORK" "$DIAG"

copy_diag() {
  sudo chown -R "$HOST_UID" "$WORK" 2>/dev/null || true
  for f in "$WORK"/*.stdout "$WORK"/geogrid.log* "$WORK"/ungrib.log "$WORK"/metgrid.log*            "$WORK"/namelist.wps "$WORK"/namelist.input "$WORK"/met-header.txt            "$WORK"/run/rsl.error.0000 "$WORK"/run/rsl.out.0000 "$WORK"/run/namelist.input; do
    [[ -f "$f" ]] && cp -f "$f" "$DIAG/$(basename "$(dirname "$f")")-$(basename "$f")" 2>/dev/null || true
  done
}
trap copy_diag EXIT
rm -rf "$WORK/source" "$WORK/soil" "$WORK/run" "$WORK/geog_extract" "$WORK/WPS_GEOG"
mkdir -p "$WORK/source" "$WORK/soil" "$WORK/geog_extract" "$WORK/WPS_GEOG"
rm -f "$WORK/use_wps_gfs_vtable" "$WORK/Vtable.source" "$WORK"/GRIBFILE.* "$WORK"/SRC:* "$WORK"/SOIL:* "$WORK"/FILE:* "$WORK"/met_em.d01.*.nc "$WORK"/geo_em.d01.nc "$WORK"/Vtable "$WORK"/geogrid.log "$WORK"/ungrib.log "$WORK"/metgrid.log

echo "$WRF_PRODUCT_ID: F$WRF_START_HOUR-F$WRF_END_HOUR; LBC ate F$BOUNDARY_END_HOUR; grid=$WRF_E_WE x $WRF_E_SN; DX/DY=$WRF_DX_METERS m; dt=$WRF_TIME_STEP s"

find "$SOURCE_DIR" -maxdepth 1 -type f \( -name '*.grib2' -o -name '*.wps.gz' \) -print | sort > "$DIAG/source-files.txt"
test -s "$DIAG/source-files.txt"
while IFS= read -r f; do ln -f "$f" "$WORK/source/$(basename "$f")"; done < "$DIAG/source-files.txt"
if [[ "$SOURCE_VTABLE" == "__WPS_GFS__" ]]; then
  touch "$WORK/use_wps_gfs_vtable"
else
  cp -f "$SOURCE_VTABLE" "$WORK/Vtable.source"
fi
cp -f "$RUNNER_DIR/shared/Vtable.GFS_SOIL" "$WORK/Vtable.soil"
ICON_READY=0
if grep -q '[.]wps[.]gz$' "$DIAG/source-files.txt"; then
  # Níveis do modelo já no formato do WPS: o ungrib só trata o solo do GFS, e o terreno de
  # origem passa a ser o do ICON (o do GFS corrigia a pressão do ICON com o terreno errado).
  ICON_READY=1
  sed -i '/ SOILHGT /d' "$WORK/Vtable.soil"
fi

python3 "$RUNNER_DIR/shared/fetch_gfs_land_support.py" --date "$RUN_DATE" --cycle "$RUN_CYCLE" --start-hour "$WRF_START_HOUR" --max-hour "$BOUNDARY_END_HOUR" --output-dir "$WORK/soil"

START_ISO="$(date -u -d "$RUN_DATE $RUN_CYCLE:00 UTC +$WRF_START_HOUR hours" +%Y-%m-%d_%H:%M:%S)"
END_ISO="$(date -u -d "$RUN_DATE $RUN_CYCLE:00 UTC +$WRF_END_HOUR hours" +%Y-%m-%d_%H:%M:%S)"
BOUNDARY_END_ISO="$(date -u -d "$RUN_DATE $RUN_CYCLE:00 UTC +$BOUNDARY_END_HOUR hours" +%Y-%m-%d_%H:%M:%S)"
START_COMPACT="$(date -u -d "$RUN_DATE $RUN_CYCLE:00 UTC +$WRF_START_HOUR hours" +%Y%m%d%H)"
END_COMPACT="$(date -u -d "$RUN_DATE $RUN_CYCLE:00 UTC +$WRF_END_HOUR hours" +%Y%m%d%H)"
START_Y="$(echo "$START_COMPACT" | cut -c1-4)"
START_M="$(echo "$START_COMPACT" | cut -c5-6)"
START_D="$(echo "$START_COMPACT" | cut -c7-8)"
START_H="$(echo "$START_COMPACT" | cut -c9-10)"
END_Y="$(echo "$END_COMPACT" | cut -c1-4)"
END_M="$(echo "$END_COMPACT" | cut -c5-6)"
END_D="$(echo "$END_COMPACT" | cut -c7-8)"
END_H="$(echo "$END_COMPACT" | cut -c9-10)"
SEG_H=$((WRF_END_HOUR-WRF_START_HOUR))
RESTART_MIN=$((SEG_H*60))

# The static WPS geography never changes. The segment workflow restores it from
# the Actions cache (WPS_GEOG_TARBALL) so a UCAR outage no longer kills a
# segment; the direct download is only the fallback for a cold cache.
GEOG_TAR="$WORK/geog.tar.gz"
if [[ -n "${WPS_GEOG_TARBALL:-}" && -s "${WPS_GEOG_TARBALL}" ]]; then
  GEOG_TAR="$WPS_GEOG_TARBALL"
  echo "GEOG: usando cache local $GEOG_TAR"
else
  curl -fL --retry 6 --retry-all-errors --retry-delay 15 --connect-timeout 30 --max-time 1200 -o "$GEOG_TAR" https://www2.mmm.ucar.edu/wrf/src/wps_files/geog_low_res_mandatory.tar.gz
fi
tar -xzf "$GEOG_TAR" -C "$WORK/geog_extract"
# Relevo, uso do solo e tipo de solo de ~1 km. Sem eles o WRF usa ~9 km e alisa as serras; por
# isso a falta é erro: todos os segmentos de uma rodada precisam do mesmo terreno.
: "${WPS_GEOG30_TARBALL:?geografia de 30 segundos não informada}"
test -s "$WPS_GEOG30_TARBALL"
TOPO_INDEX="$(find "$WORK/geog_extract" -type f -path '*/topo_gmted2010_5m/index' -print -quit)"
test -n "$TOPO_INDEX"
GEOG_ROOT="$(dirname "$(dirname "$TOPO_INDEX")")"
cp -a "$GEOG_ROOT/." "$WORK/WPS_GEOG/"
tar -xzf "$WPS_GEOG30_TARBALL" -C "$WORK/WPS_GEOG"

for d in topo_gmted2010_5m modis_landuse_20class_5m_with_lakes soiltype_top_5m soiltype_bot_5m greenfrac_fpar_modis_5m topo_gmted2010_30s modis_landuse_20class_30s_with_lakes soiltype_top_30s soiltype_bot_30s varsso soiltemp_1deg albedo_modis maxsnowalb_modis lai_modis_10m; do
  test -f "$WORK/WPS_GEOG/$d/index" || { echo "GEOG AUSENTE: $d" >&2; exit 31; }
done

# Passo de tempo adaptativo (WRF_ADAPTIVE_DT=0 desliga). O passo sobe enquanto o CFL
# permite e desce sozinho em convecção forte; as saídas continuam nos horários exatos.
DX_KM=$(( WRF_DX_METERS / 1000 ))
(( DX_KM >= 1 )) || DX_KM=1
WRF_MAX_TIME_STEP="${WRF_MAX_TIME_STEP:-$(( 8 * DX_KM ))}"
WRF_MIN_TIME_STEP="${WRF_MIN_TIME_STEP:-$(( 3 * DX_KM ))}"
(( WRF_MAX_TIME_STEP >= WRF_TIME_STEP )) || WRF_MAX_TIME_STEP="$WRF_TIME_STEP"
(( WRF_MIN_TIME_STEP <= WRF_TIME_STEP )) || WRF_MIN_TIME_STEP="$WRF_TIME_STEP"
if [[ "${WRF_ADAPTIVE_DT:-1}" == "1" ]]; then
  ADAPTIVE_NML=" use_adaptive_time_step=.true.,
 step_to_output_time=.true.,
 target_cfl=1.2,
 target_hcfl=0.84,
 max_step_increase_pct=5,
 starting_time_step=$WRF_TIME_STEP,
 max_time_step=$WRF_MAX_TIME_STEP,
 min_time_step=$WRF_MIN_TIME_STEP,
 adaptation_domain=1,"
  echo "$WRF_PRODUCT_ID: passo adaptativo ligado (inicial ${WRF_TIME_STEP}s, faixa ${WRF_MIN_TIME_STEP}-${WRF_MAX_TIME_STEP}s)"
else
  ADAPTIVE_NML=" use_adaptive_time_step=.false.,"
fi

# Microfísica: opções só da NSSL (mp_physics=18). hail=granizo separado do graupel, ccn=CCN previsto;
# a densidade prevista de graupel e granizo é o padrão da 4.8.
MP_NML=""
if [[ "${WRF_MP_PHYSICS:-8}" == "18" ]]; then
  MP_NML=" nssl_2moment_on=1,
 nssl_3moment=0,
 nssl_hail_on=1,
 nssl_ccn_on=1,"
fi
if [[ "${WRF_HAILCAST:-0}" == "1" ]]; then
  MP_NML="$MP_NML
 hailcast_opt=1,
 haildt=60.,"
fi
echo "$WRF_PRODUCT_ID: mp_physics=${WRF_MP_PHYSICS:-8}, moist_adv_opt=${WRF_MOIST_ADV_OPT:-1}, scalar_adv_opt=${WRF_SCALAR_ADV_OPT:-1}, HAILCAST=${WRF_HAILCAST:-0}"

cat > "$WORK/namelist.wps" <<EOF
&share
 wrf_core='ARW',
 max_dom=1,
 start_date='$START_ISO',
 end_date='$BOUNDARY_END_ISO',
 interval_seconds=10800,
 io_form_geogrid=2,
/
&geogrid
 parent_id=1,
 parent_grid_ratio=1,
 i_parent_start=1,
 j_parent_start=1,
 e_we=$WRF_E_WE,
 e_sn=$WRF_E_SN,
 geog_data_res='gmted2010_30s+modis_30s_lake+30s+lowres',
 dx=$WRF_DX_METERS,
 dy=$WRF_DY_METERS,
 map_proj='lambert',
 ref_lat=$WRF_REF_LAT,
 ref_lon=$WRF_REF_LON,
 truelat1=-25.0,
 truelat2=-35.0,
 stand_lon=$WRF_STAND_LON,
 geog_data_path='/work/WPS_GEOG',
 opt_geogrid_tbl_path='/comsoftware/wrf/WPS/geogrid/',
/
&ungrib
 out_format='WPS',
 prefix='SRC',
/
&metgrid
 fg_name='SRC','SOIL',
 io_form_metgrid=2,
 opt_metgrid_tbl_path='/comsoftware/wrf/WPS/metgrid/',
/
EOF

cat > "$WORK/namelist.input" <<EOF
&time_control
 run_days=0,
 run_hours=$SEG_H,
 run_minutes=0,
 run_seconds=0,
 start_year=$START_Y,
 start_month=$START_M,
 start_day=$START_D,
 start_hour=$START_H,
 end_year=$END_Y,
 end_month=$END_M,
 end_day=$END_D,
 end_hour=$END_H,
 interval_seconds=10800,
 input_from_file=.true.,
 history_interval=$WRF_HISTORY_INTERVAL_MINUTES,
 nwp_diagnostics=1,
 frames_per_outfile=1,
 restart=.false.,
 restart_interval=$RESTART_MIN,
 io_form_history=2,
 io_form_restart=2,
 io_form_input=2,
 io_form_boundary=2,
/
&domains
 time_step=$WRF_TIME_STEP,
 time_step_fract_num=0,
 time_step_fract_den=1,
$ADAPTIVE_NML
 max_dom=1,
 e_we=$WRF_E_WE,
 e_sn=$WRF_E_SN,
 e_vert=45,
 p_top_requested=5000,
 num_metgrid_levels=14,
 num_metgrid_soil_levels=4,
 dx=$WRF_DX_METERS,
 dy=$WRF_DY_METERS,
 grid_id=1,
 parent_id=0,
 i_parent_start=1,
 j_parent_start=1,
 parent_grid_ratio=1,
 parent_time_step_ratio=1,
 feedback=0,
 smooth_option=0,
/
&physics
 physics_suite='CONUS',
 mp_physics=${WRF_MP_PHYSICS:-8},
$MP_NML
 do_radar_ref=1,
 cu_physics=0,
 ra_lw_physics=4,
 ra_sw_physics=4,
 bl_pbl_physics=1,
 sf_sfclay_physics=1,
 sf_surface_physics=2,
 radt=5,
 bldt=0,
 cudt=0,
 icloud=1,
 num_land_cat=21,
 sf_urban_physics=0,
 fractional_seaice=1,
/
&fdda
/
&dynamics
 hybrid_opt=2,
 w_damping=1,
 w_crit_cfl=1.2,
 epssm=0.2,
 diff_opt=2,
 km_opt=4,
 diff_6th_opt=0,
 diff_6th_factor=0.12,
 base_temp=290.,
 damp_opt=3,
 zdamp=5000.,
 dampcoef=0.2,
 khdif=0,
 kvdif=0,
 non_hydrostatic=.true.,
 moist_adv_opt=${WRF_MOIST_ADV_OPT:-1},
 scalar_adv_opt=${WRF_SCALAR_ADV_OPT:-1},
 gwd_opt=1,
/
&bdy_control
 spec_bdy_width=5,
 specified=.true.,
 nested=.false.,
/
&grib2
/
&namelist_quilt
 nio_tasks_per_group=0,
 nio_groups=1,
/
EOF

if [[ "$ICON_READY" == "1" ]]; then
  while IFS= read -r f; do
    FH="$(basename "$f" .wps.gz)"; FH="$((10#${FH#icon_f}))"
    gzip -dc "$f" > "$WORK/SRC:$(date -u -d "$RUN_DATE $RUN_CYCLE:00 UTC +$FH hours" +%Y-%m-%d_%H)"
  done < "$DIAG/source-files.txt"
fi
chmod -R a+rwX "$WORK"

RUNTIME_HELPER="$RUNNER_DIR/shared/ensure_wrf_runtime.sh"
test -s "$RUNTIME_HELPER" || { echo "Runtime helper ausente: $RUNTIME_HELPER" >&2; exit 12; }

docker run --rm --entrypoint /bin/bash -e LOCAL_USER_ID="$HOST_UID" -e OMPI_ALLOW_RUN_AS_ROOT=1 -e OMPI_ALLOW_RUN_AS_ROOT_CONFIRM=1 -e WRF_BOUNDARY_ONLY="${WRF_BOUNDARY_ONLY:-0}" -e WRF_EXTERNAL_MPI="${WRF_EXTERNAL_MPI:-0}" -e WRF_PRODUCT_ID="$WRF_PRODUCT_ID" -e ICON_READY="$ICON_READY" -v "$WORK:/work" -v "$RUNTIME_HELPER:/ensure_runtime.sh:ro" "$IMAGE" -lc '
set -euo pipefail
cd /work
echo "$WRF_PRODUCT_ID: WRF_BOUNDARY_ONLY=${WRF_BOUNDARY_ONLY:-0}"
LETTERS=(AAA AAB AAC AAD AAE AAF AAG AAH AAI AAJ AAK AAL AAM AAN AAO AAP AAQ AAR AAS AAT AAU AAV AAW AAX AAY AAZ)

IDX=0
rm -f GRIBFILE.* Vtable
while IFS= read -r FILE; do
  if [ "$IDX" -ge 26 ]; then exit 42; fi
  LINK_NAME=${LETTERS[$IDX]}
  ln -sf "$FILE" "GRIBFILE.$LINK_NAME"
  IDX=$((IDX+1))
done < <(find /work/source -maxdepth 1 -type f -name "*.grib2" -print | sort)
if test -f /work/use_wps_gfs_vtable; then
  ln -sf /comsoftware/wrf/WPS/ungrib/Variable_Tables/Vtable.GFS Vtable
else
  ln -sf /work/Vtable.source Vtable
fi

echo "=== GEOGRID ==="
/comsoftware/wrf/WPS/geogrid.exe 2>&1 | tee geogrid.stdout || { cat geogrid.stdout; cat geogrid.log 2>/dev/null || true; exit 41; }
test -f geo_em.d01.nc || { cat geogrid.stdout; exit 41; }
echo "=== ATMOSFERA (ICON) ==="
test "$ICON_READY" = 1 || /comsoftware/wrf/WPS/ungrib.exe 2>&1 | tee ungrib-source.stdout || { cat ungrib-source.stdout; cat ungrib.log 2>/dev/null || true; exit 43; }
ls -lh SRC:* || { cat ungrib-source.stdout 2>/dev/null || true; cat ungrib.log 2>/dev/null || true; exit 43; }

sed -i -E "s/^[[:space:]]*prefix[[:space:]]*=.*/ prefix = \"SOIL\",/" namelist.wps
IDX=0
rm -f GRIBFILE.* Vtable
while IFS= read -r FILE; do
  if [ "$IDX" -ge 26 ]; then exit 44; fi
  LINK_NAME=${LETTERS[$IDX]}
  ln -sf "$FILE" "GRIBFILE.$LINK_NAME"
  IDX=$((IDX+1))
done < <(find /work/soil -maxdepth 1 -type f -name "*.grib2" -print | sort)
ln -sf /work/Vtable.soil Vtable
echo "=== UNGRIB SOLO GFS ==="
/comsoftware/wrf/WPS/ungrib.exe 2>&1 | tee ungrib-soil.stdout || { cat ungrib-soil.stdout; cat ungrib.log 2>/dev/null || true; exit 45; }
ls -lh SOIL:* || { cat ungrib-soil.stdout; cat ungrib.log 2>/dev/null || true; exit 45; }

echo "=== METGRID ==="
/comsoftware/wrf/WPS/metgrid.exe 2>&1 | tee metgrid.stdout || { cat metgrid.stdout; cat metgrid.log 2>/dev/null || true; exit 46; }
FIRST_MET=$(find . -maxdepth 1 -name "met_em.d01.*.nc" -print | sort | head -1)
test -n "$FIRST_MET" || { cat metgrid.stdout; cat metgrid.log 2>/dev/null || true; exit 46; }
ncdump -h "$FIRST_MET" > met-header.txt
NUM_LEVELS=$(sed -n -E "s/^[[:space:]]*num_metgrid_levels = ([0-9]+) ;/\1/p" met-header.txt | head -1)
NUM_SOIL=$(sed -n -E "s/^[[:space:]]*num_sm_layers = ([0-9]+) ;/\1/p" met-header.txt | head -1)
test -n "$NUM_LEVELS"
test -n "$NUM_SOIL"
sed -i -E "s/num_metgrid_levels=[0-9]+/num_metgrid_levels=$NUM_LEVELS/" namelist.input
sed -i -E "s/num_metgrid_soil_levels=[0-9]+/num_metgrid_soil_levels=$NUM_SOIL/" namelist.input

mkdir -p run
cp -a /comsoftware/wrf/WRF/run/. run/
cp namelist.input run/namelist.input
cp met_em.d01.*.nc run/
/bin/bash /ensure_runtime.sh /work/run
cd run

echo "=== REAL.EXE ==="
mpirun --allow-run-as-root --oversubscribe --bind-to none -np 4 /comsoftware/wrf/WRF/main/real.exe || { STATUS=$?; tail -240 rsl.error.0000 || true; exit "$STATUS"; }
test -s wrfinput_d01
test -s wrfbdy_d01

if [[ "${WRF_BOUNDARY_ONLY:-0}" == "1" ]]; then
  echo "=== $WRF_PRODUCT_ID: LBC do segmento preparada; WRF forecast sera executado no restart ==="
  ls -lh wrfbdy_d01
  exit 0
fi

if [[ "${WRF_EXTERNAL_MPI:-0}" == "1" ]]; then
  echo "=== $WRF_PRODUCT_ID: wrf.exe roda em vários runners (fora deste contêiner) ==="
  exit 0
fi

echo "=== WRF $WRF_PRODUCT_ID / REFL_10CM NATIVO ==="
report_rsl() { for f in rsl.error.*; do echo "===== $f: $(grep -ci cfl "$f" || true) linhas com CFL ====="; grep -iE "cfl|fatal|error|nan|sigsegv|forrtl" "$f" | head -n 40 || true; tail -n 40 "$f" || true; done; }
mpirun --allow-run-as-root --oversubscribe --bind-to none -np 4 /comsoftware/wrf/WRF/main/wrf.exe 2>&1 | tee wrf.stdout || { STATUS=$?; report_rsl; exit "$STATUS"; }
grep -q "SUCCESS COMPLETE WRF" rsl.error.0000 || { report_rsl; exit 51; }
ls -lh wrfout_d01_* wrfrst_d01_* wrfbdy_d01 | tee /work/wrf-files.txt
'

if [[ "${WRF_EXTERNAL_MPI:-0}" == "1" && "${WRF_BOUNDARY_ONLY:-0}" != "1" ]]; then
  set +e
  bash "$RUNNER_DIR/shared/mpi_multi_run.sh" "$WORK/run" 2>&1 | tee "$WORK/wrf-multi.stdout"
  MPI_RC=${PIPESTATUS[0]}
  set -e
  if ! grep -q "SUCCESS COMPLETE WRF" "$WORK/run/rsl.error.0000" 2>/dev/null; then
    for f in "$WORK/run"/rsl.error.0000; do grep -iE "cfl|fatal|error|nan|sigsegv|forrtl" "$f" | head -n 40; tail -n 40 "$f"; done || true
    echo "WRF $WRF_PRODUCT_ID em vários runners falhou (mpirun=$MPI_RC)" >&2
    exit 51
  fi
  ls -lh "$WORK/run"/wrfout_d01_* "$WORK/run"/wrfrst_d01_* "$WORK/run/wrfbdy_d01" | tee "$WORK/wrf-files.txt"
fi

if [[ "${WRF_BOUNDARY_ONLY:-0}" != "1" ]]; then
  EXPECTED_RESTART_TIME="$(date -u -d "$RUN_DATE $RUN_CYCLE:00 UTC +$WRF_END_HOUR hours" +%Y-%m-%d_%H:%M:%S)"
  EXPECTED_RESTART="$WORK/run/wrfrst_d01_$EXPECTED_RESTART_TIME"
  test -s "$EXPECTED_RESTART" || { echo "WRF nao produziu o checkpoint esperado: $EXPECTED_RESTART" >&2; ls -lh "$WORK/run"/wrfrst_d01_* >&2 || true; exit 52; }
  # Resumo de desempenho: passos integrados e custo médio por passo (dt fixo x adaptativo).
  awk '/Timing for main/ {n++; for(i=1;i<=NF;i++) if($i=="elapsed") s+=$(i-1)} END {if(n) printf "WRF desempenho: %d passos, %.2f s/passo, %.1f min integrando\n", n, s/n, s/60}' "$WORK/run/rsl.error.0000" || true
  # Benchmark opcional (só quando WRF_BENCH_IMAGES vem do workflow); nunca derruba o segmento.
  if [[ -n "${WRF_BENCH_IMAGES:-}" ]]; then
    bash "$RUNNER_DIR/shared/bench_wrf_images.sh" "$WORK" "$RUNTIME_HELPER" || echo "Benchmark falhou (o segmento não é afetado)"
  fi
fi
