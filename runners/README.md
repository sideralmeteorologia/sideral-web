# SIDERAL WRF runners

## Runtime layout

- `<profile>/icon/`: ICON atmospheric ingestion and WPS Vtable.
- `<profile>/shared/`: region-specific checkpoint, restart and product handling.
- `<profile>/wrf2/`: WRF2 product catalog/configuration.
- `runners/shared/`: one common severe-diagnostics engine, ICON/GFS-soil helpers and WPS tables.

Active products:
- CBR 4 km — WRF1 and WRF2, ICON.
- TARC 3 km — WRF1 and WRF2, ICON.
- Sudeste 4 km and 5 km — WRF1 and WRF2, ICON.
- METBR 4 km — WRF1 and WRF2, ICON.
- CIM 4 km, 5 km and 8 km — WRF1 and WRF2, ICON.
- Temporary SUL 4 km pilot — WRF1, ICON.

Atmospheric initial and boundary conditions use ICON only. GFS is retained only as an ancillary soil/surface input for WPS; it is never used as an atmospheric fallback. ECMWF atmospheric adapters and the old root-level `wrf/` payload are retired. Every Actions run rebuilds its isolated `wrf/` runtime from these versioned runner directories.

The common severe engine declares 35 diagnostics: SBCAPE, MLCAPE, MUCAPE, CIN, LCL, STP/SCP, SRH 0–1/0–3 km, 0–6 km bulk shear/effective-shear proxy, PWAT, theta-e and 850 hPa advection, winds at 850/500 hPa, vorticity, omega, MSLP, thickness, K/Total Totals, 10 m wind maximum and gust where emitted, updraft helicity/vertical velocities, graupel, hail and column-maximum reflectivity. Each product reports per-frame availability and calculation methods/inputs in `metadata.json`; unavailable source fields are not fabricated or silently replaced with zero.

`WSPD10MAX` is the maximum 10 m wind speed over the WRF history interval, not an instantaneous surface gust. `GUST/WINDGUST` stays a separate field and is included only when emitted by WRF surface physics.

The new CIM 4 km grid was sized proportionally to retain approximately the CIM 5 km physical footprint: 559×469 staggered points (558×468 mass points). This is a proposed configuration and must pass the first-run WRFOUT grid validation before being treated as operational.
