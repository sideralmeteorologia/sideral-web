# SIDERAL WRF runners

## Fonte de execução

A fonte operacional dos novos produtos fica em `runners/pilot_rebuild/`. Cada produto possui uma cópia completa e independente do runner de referência WRF Teste, sem chamar os antigos executores regionais e sem reconstruir uma pasta genérica `wrf/`.

Cada diretório de produto contém:
- `profile.env`: grade, resolução, timestep, MPI, domínio e janela ICON.
- `icon/`: seleção do ciclo, download dos passos, regradeamento e Vtable.
- `shared/`: cold start, WPS/REAL/WRF, reinício, pós-processamento, perfil vertical, diagnósticos severos, checkpoint e consolidação.
- `catalogs/wrf.json` e `catalogs/wrf2.json`: catálogo específico da variante.

O executor real é próprio de cada diretório. `.github/workflows/wrf-pilot-segment.yml` compartilha somente a sequência mecânica do GitHub Actions (setup, transporte do checkpoint e chamadas); não contém executores de região nem importa scripts antigos.

## Produtos isolados

| Produto | Grade | Horizonte | Pastas |
|---|---:|---:|---|
| CBR | 4 km | F000–F042 | `cbr4`, `cbr4-wrf2` |
| TARC | 3 km | F000–F048 | `tarc3`, `tarc3-wrf2` |
| TSA (Sul inteiro, NSSL 2-moment) | 3 km | F000–F042 | `tsa3`, `tsa3-wrf2` |
| Sudeste | 4 km | F000–F048 | `sudeste4`, `sudeste4-wrf2` |
| Sudeste | 5 km | F000–F048 | `sudeste5`, `sudeste5-wrf2` |
| METBR | 4 km | F000–F042 | `metbr4`, `metbr4-wrf2` |
| CIM | 4 km | F000–F042 | `cim4`, `cim4-wrf2` |
| CIM | 5 km | F000–F042 | `cim5`, `cim5-wrf2` |
| CIM | 8 km | F000–F042 | `cim8`, `cim8-wrf2` |

Cada variante WRF1/WRF2 tem seu próprio diretório, perfil e catálogo. Os perfis usam quatro processos MPI como o WRF Teste; grade, resolução e timestep permanecem próprios de cada domínio.

## Execução e publicação

Cada previsão é encadeada em segmentos de três horas. O primeiro executa cold start; os seguintes restauram o TAR do restart exato e continuam o WRF. O merge valida a grade, remove horários repetidos, verifica os arquivos NPZ e preserva o perfil vertical F000.

O produto consolidado (JSON, catálogo, grade, perfil vertical e frames NPZ) é publicado em uma GitHub Release específica para cada produto/variante. Os TARs de restart e os produtos de segmentos são apenas transporte intermediário entre jobs; não substituem a Release pública final.

## Diagnósticos severos

O núcleo copiado dentro de cada runner declara 35 diagnósticos, incluindo SBCAPE/MLCAPE/MUCAPE, CIN, LCL, STP/SCP, SRH, cisalhamento, PWAT, theta-e, vento, vorticidade, omega, helicidade, velocidades verticais, graupel, granizo e refletividade máxima derivada. O JSON informa disponibilidade por frame e métodos/entradas utilizados; campo ausente não é fabricado nem substituído por zero.

`WSPD10MAX` representa o máximo do vento a 10 m no intervalo de histórico do WRF, não uma rajada instantânea. `GUST/WINDGUST` permanece separado e só é incluído quando o WRF o emite.

## Piloto de referência e legado

`runners/sul` permanece como piloto original WRF Teste. `runners/shared` continua para esse piloto; os 16 novos clones possuem cópias locais dos componentes de execução.

Os antigos executores regionais e seus catálogos duplicados foram removidos dos diretórios operacionais. O inventário e os metadados antigos permanecem somente no arquivo histórico de auditoria. A CI valida a arquitetura, sintaxe, catálogos, checkpoint TAR e fixture NetCDF; isso não substitui a conclusão de uma previsão real nem a publicação da Release.
