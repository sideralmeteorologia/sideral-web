# Runner WRF baseado no WRF Teste

Este diretório é uma cópia independente do processo piloto de referência: fetch e seleção de ciclo ICON, regradeamento, WPS, REAL, WRF, restart, pós-processamento, grade nativa, perfil vertical, diagnósticos severos e empacotamento de checkpoint.

Toda execução usa os utilitários versionados dentro do próprio diretório deste produto. A pasta contém configuração de domínio, tabelas, catálogos WRF1/WRF2 e testes próprios.

Cada previsão é dividida em segmentos de três horas. O checkpoint nativo é transferido para o próximo segmento e a publicação JSON/NPZ é feita somente depois da consolidação e validação da rodada completa.
