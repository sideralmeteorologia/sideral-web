# SIDERAL MULTIMODELS 0.25

Motor Python independente para combinar ECMWF IFS Open Data, NOAA GFS e DWD ICON Global em uma grade global comum de **0,25°**.

Esta versão substitui a implementação 0,5°/YAML único. Código-fonte, configuração JSON, testes e extratores são arquivos versionados normais do repositório. Não há motor Base64 embutido no workflow, código executável HTML nem ZIP reconstruído em runtime.

## Saídas legíveis no navegador

A execução gera um JSON independente para cada variável e hora de previsão em `output/YYYYMMDDHH/fields/`:

- `t2m_f000.json`, `d2m_f000.json`, `u10_f000.json`, `v10_f000.json`, `msl_f000.json`, `tp6h_f000.json`;
- a mesma família para cada lead disponível, de seis em seis horas;
- `manifest.json` e `qc.json`.

Cada JSON contém metadados explícitos, unidades, validade UTC e matrizes `values`, `spread`, `nmodels` e `agreement`. A grade tem 721 linhas por 1440 colunas, latitude inicial -90°, longitude inicial -180°, passo 0,25° e ordem latitude-major. Valores sem suporte suficiente são `null`, nunca NaN, Infinity ou zeros inventados. Cada arquivo pode ser buscado e analisado separadamente pelo navegador.

A publicação gera uma GitHub Release pública e um espelho `raw.githubusercontent.com` com CORS, descrito por manifesto. O publicador divide volumes grandes automaticamente entre várias Releases e branches raw.

## Fontes e método

- ECMWF IFS Open Data (grade de origem 0,25°).
- NOAA/NCEP GFS 0,25° via NOMADS.
- DWD ICON Global (grade nativa não estruturada; regrade por vizinho mais próximo).
- Grades regulares usam interpolação linear.
- O consenso é uma média aritmética ponto a ponto, usando apenas valores finitos e o número mínimo de modelos configurado.
- `spread` representa o desvio padrão entre modelos; `agreement` é índice descritivo baseado no spread, não uma probabilidade calibrada.
- `tp6h` só é calculada quando os metadados GRIB permitem identificar uma janela de seis horas.

## Executar localmente

Requer Python 3.11+, bibliotecas ecCodes compatíveis com o ambiente e os pacotes de `requirements.txt`.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e ".[test]"
python -m sideral_multimodels_025 doctor --config config.json
python -m pytest -q
python -m sideral_multimodels_025 run --config config.json --date 20261201 --cycle 00 --hours "0,6,12" --raw-dir data/raw --output-dir output
```

No Windows, ative o ambiente com `.venv\\Scripts\\activate`.

## GitHub Actions

O workflow `.github/workflows/sideral-multimodels-025.yml` executa testes, baixa GRIB2, gera JSONs individuais e os publica diretamente em Releases e no espelho raw. Os produtos finais não dependem de `actions/upload-artifact`.

## Integridade e atribuição

Cada JSON é validado antes da publicação. O manifesto registra tamanho, SHA-256, variável, lead e URLs públicas. Preserve a atribuição e os termos de ECMWF, NOAA/NCEP e DWD ao redistribuir os dados.
