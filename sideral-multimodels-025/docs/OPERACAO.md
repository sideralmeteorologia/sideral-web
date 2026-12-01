# Operação — Multimodels 0.25

1. Instala ecCodes e Python 3.11.
2. Executa `pytest` e a verificação de dependências antes de baixar dados.
3. Resolve data/ciclo UTC e limita leads aos horizontes nativos disponíveis.
4. Baixa GRIB2 de ECMWF, GFS e ICON; dados temporários ficam separados dos produtos finais.
5. Extrai, normaliza unidades, regradeia para 0,25° e calcula média, spread, número de modelos e índice de concordância.
6. Escreve um JSON por variável e lead, convertendo valores não finitos em `null`.
7. Valida manifesto, estrutura das matrizes e todos os JSONs; publica via `.github/scripts/publish_model_release.py`.

## Falhas

A execução falha antes da publicação se um modelo configurado não puder ser obtido, se campos obrigatórios não puderem ser lidos, se a grade ICON estiver ausente/incompatível ou se qualquer JSON for inválido. Não cria arquivos substitutos vazios.

## Grade

A grade global esperada é 721 × 1440. Testes unitários verificam dimensões e limites de latitude/longitude. Uma execução meteorológica real continua necessária para validar a disponibilidade atual dos provedores.
