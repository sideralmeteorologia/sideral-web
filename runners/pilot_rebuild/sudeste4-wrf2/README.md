# Runner WRF baseado no WRF Teste

Este diretório é um clone isolado do fluxo piloto de referência. Ele contém o fetcher ICON, seleção de ciclo, regradeamento, WPS, REAL, WRF, restart, pós-processamento, perfil vertical, diagnósticos severos e empacotamento de checkpoint.

O runner não usa a árvore wrf/, restore_wrf_runtime.py nem arquivos executáveis dos runners regionais antigos. Toda dependência operacional é resolvida dentro deste diretório.

profile.env é a configuração de domínio: grade escalonada, resolução, passo temporal, MPI, janela ICON e metadados do produto. As variantes WRF e WRF2 possuem catálogos próprios em catalogs/.

Cada execução é dividida em blocos de 3 horas, transfere somente o checkpoint necessário entre jobs e publica o produto JSON/NPZ completo em uma GitHub Release.
