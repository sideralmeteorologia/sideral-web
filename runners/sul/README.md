# Teste Wrf — Sul 4 km

Runner piloto independente para WRF, com GFS como fonte atmosférica e domínio Lambert centrado em 28°S, 53,5°W.

- Grade: 271 × 335 pontos; DX/DY = 4.000 m.
- Passo temporal: 24 s; saída horária.
- Piloto: 6 horas em dois segmentos de 3 horas.
- Restart: arquivo `wrfrst_d01_*` exato de F003, namelist e `wrfbdy_d01` transportados em `sul-checkpoint-f003.tar`; o TAR preserva os nomes nativos com `HH:MM:SS`, é extraído antes do restart e o segmento seguinte confere o checkpoint F006.
- Diagnósticos: logs e diretórios WRF são enviados em `sul-diagnostics-failure.tar`, evitando que `upload-artifact@v4` rejeite caminhos nativos com `:`.
- Publicação: produtos NPZ e metadados JSON consolidados em GitHub Release `sideral-data-teste-wrf-latest`, com manifesto raw para leitura no navegador.
- Imagem WRF/WPS fixada por digest para manter os executáveis e as tabelas consistentes entre jobs.

O workflow publica somente depois que os dois segmentos, o restart e a validação de grade/produtos forem concluídos. A execução pode ser iniciada manualmente em Actions; alterações na própria área `runners/sul/` também disparam o piloto na branch `main`.

Este runner não depende de executores ou catálogos dos perfis legados.
