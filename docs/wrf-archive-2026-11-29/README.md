# Inventário WRF congelado — 2026-11-29

Este diretório registra o estado de configuração antes da retirada dos workflows WRF antigos.

- Snapshot da branch `main`: `67c4fba069b4098eb643aa5d651b90dce7424ad7`
- Inventário completo: `configuration-inventory.json`
- A lista `workflows` contém caminho, blob SHA, domínio, resolução, fonte e decisão para cada workflow WRF.
- `sourceFiles.parameterProfiles` e `sourceFiles.variableCatalogs` guardam os SHAs exatos dos perfis e catálogos originais.
- Os arquivos originais de `runners/parameters/` e `runners/*/shared/*variable_catalog*.json` permanecem versionados no repositório.

## Configuração operacional desejada

Somente estes seis workflows devem permanecer ativos:

- `.github/workflows/cbr-wrf-4km-wrf2-icon.yml`
- `.github/workflows/cim-wrf-5km-wrf2-icon.yml`
- `.github/workflows/metbr-wrf-4km-wrf2-icon.yml`
- `.github/workflows/sudeste-wrf-4km-wrf2-icon.yml`
- `.github/workflows/sudeste-wrf-5km-wrf2-icon.yml`
- `.github/workflows/tarc-wrf-3km-wrf2-icon.yml`

Todos usam `MODEL_VARIANT=wrf2`, `SOURCE_MODEL=icon` e `WRF2_TOMORROW=1`. O deslocamento de +24 h já aparece nos scripts de checkpoint de CIM5 e TARC; os demais motores devem continuar sendo validados por domínio antes da primeira previsão operacional.

## Regra para a reforma

Não usar nome de workflow como fonte de verdade da área. Preservar resolução (DX/DY), e_we/e_sn, projeção, centro/referência, limites geográficos quando declarados e, sobretudo, os arrays nativos XLAT/XLONG ou geo_em.d01.nc. O inventário marca como `null` os limites não especificados, sem inventar uma caixa geográfica.

O histórico Git no commit indicado mantém os fontes exatos para recuperação mesmo depois de remover os workflows antigos de `.github/workflows/`.
