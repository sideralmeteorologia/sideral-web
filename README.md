# Sideral Backend V3 — Runtime

API HTTP da Sideral Meteorologia. O ponto de entrada de produção é `server.py`.

## Instalação e inicialização

```bash
python -m pip install -r requirements.txt
python server.py
```

O `Procfile` já inicia o serviço com `python server.py`. O runtime usa Python 3.11.

## Configuração de ambiente

Configure variáveis no painel de ambiente do serviço; nunca inclua valores secretos em arquivos versionados.

| Variável | Uso |
|---|---|
| `PORT` | Porta fornecida pela plataforma de hospedagem. |
| `HOST` | Host de bind; em produção deve ser `0.0.0.0`. |
| `METBR_SKEWT_GITHUB_TOKEN` | Token privado usado pelo servidor para disparar os trabalhos de sondagem e ler os arquivos publicados. Nunca enviar ao navegador. |
| `REDEMET_API_KEY` | Chave para produtos protegidos da REDEMET, quando utilizados. |
| `SIDERAL_REMOTE_MODELS_ENABLED` | `1` para consultar produtos numéricos publicados remotamente; `0` para desabilitar a fonte remota. |
| `SIDERAL_MODEL_DATA_DIR` | Diretório local opcional para dados numéricos. |
| `SIDERAL_MODEL_CACHE_DIR` | Diretório local opcional para cache de mapas calculados. |
| `RADAR_V3_INPUT` | Diretório de entrada para volumes de radar. |
| `RADAR_V3_CACHE` | Diretório de cache dos volumes de radar. |
| `RADAR_V3_CPTEC_RAW` | Worker opcional de volumes CPTEC; desabilitado por padrão (`0`). |
| `RADAR_V3_FEEDS` | Feeds opcionais do subsistema de radar; vazio por padrão. |
| `SIDERAL_ADAPTER_CACHE` | Diretório do cache de quadros convertidos (padrão `/tmp/sideral-adapter-cache`). |
| `SIDERAL_ADAPTER_CACHE_BYTES` | Limite do cache em disco (padrão 1,5 GB). |
| `SIDERAL_SKEWT_REPOSITORY` | Repositório dos workflows de Skew-T por clique (padrão `sideralmeteorologia/sideral-web`). |
| `SIDERAL_SKEWT_RELEASE_REPOSITORY` | Repositório das releases de Skew-T pré-gerados (padrão `sideralmeteorologia/sideral-web`). |
| `SIDERAL_NOTICE_UNTIL` | Fim do aviso de manutenção do site em ISO-8601 UTC (padrão `2026-12-05T19:00:00Z`). |
| `SIDERAL_NOTICE_ENABLED` | `0` desliga o aviso de manutenção imediatamente. |

As origens CORS permitidas são fixas no código V3: HTTP e HTTPS para `sideralmeteorologia.com.br`, `www.sideralmeteorologia.com.br` e `sideral-teste.pages.dev`. Não use `*`.

## Origem dos dados meteorológicos (dez/2026)

Os dados vêm das publicações de `sideralmeteorologia/sideral-web` (branches raw
`sideral-data-<produto>-latest`). O site continua chamando
`/api/data/<fonte>/<branch>/<arquivo>`; `backend/v3/release_adapter.py` lê o
`manifest.json` da publicação e entrega no formato que as páginas já usam:

- WRF (CIM, CBR, METBR, TARC, Sudeste): converte os quadros `.npz` em
  `metadata.json`, `grid.json` e `frames/fNNN.json.gz` (cache em disco).
- WRF Brasil 21 km: serve os JSON legados de `wrf_publish/`.
- NWP global (`/api/data/global/sideral-data-global-nwp-latest/...` ou
  `nwp-data/...`): resolve os caminhos lógicos e remove URLs relativas dos manifestos.

Nomes de branch antigos (`cim-wrf-3km-icon-data`, `metbr-json-data`, ...) são
aceitos como apelidos (`LEGACY_ALIASES`). Produtos sem publicação respondem 404
"Arquivo meteorológico não publicado". Os repositórios antigos
(`progames12301-hash/sideral-backend`, `slaksjsjjjjjj-dev/multimodelsss`) não
existem mais.

## Arquitetura

- `server.py`: servidor HTTP V3, registro explícito de rotas, validação de corpo, CORS e respostas públicas.
- `backend/v3/`: proxy de dados com allowlist de caminho, cache limitado, deduplicação de chamadas, filas e retentativas controladas; gateways para publicações e fontes externas.
- `backend/models/`: catálogo, ingestão de arquivos publicados, processamento e renderização de campos meteorológicos.
- `backend/radar_v3/`: leitura e entrega de volumes de radar e adaptadores de fonte.
- `stations_*.py`: agregadores de estações meteorológicas.
- `server_legacy.py`: compatibilidade interna limitada a métodos chamados por rotas V3 explicitamente permitidas. Não é o roteador principal e não possui fallback de rota pública.

## Segurança e publicação

O navegador consulta diretamente `https://sideral-backend.onrender.com/api/...`. O CORS limita quais origens de navegador podem ler respostas; CORS não autentica clientes não-browser nem substitui rate limit e autenticação de API.

Tokens de trabalho, chaves de API, URL de origem e identificadores de publicação ficam apenas nas variáveis privadas do backend. Não publique `.env`, tokens ou arquivos de cache.

## Verificação local

```bash
python -m py_compile server.py server_legacy.py
python -m unittest discover -s tests -v
```

A suíte incluída cobre os caminhos publicados do catálogo multimodelos, manifesto CMC/GDPS, allowlist dos modelos WRF, rotas do satélite e retentativa limitada quando a conexão com a fonte tem uma falha transitória. Os testes não disparam chamadas reais aos provedores.


## Pacote Runtime V3

Este arquivo descreve somente a publicação do serviço HTTP. O ponto de entrada é `server.py`; `server_legacy.py` permanece como biblioteca interna de compatibilidade para um conjunto fechado de serviços ainda em uso, não como roteador HTTP público.

Para instalar e iniciar:

```bash
python -m pip install -r requirements.txt
python server.py
```

O pacote de runtime inclui apenas módulos importados pelo servidor e por adaptadores explicitamente habilitados, geometrias de mapa usadas na renderização e dependências meteorológicas necessárias. Não inclui protótipos HTML, dumps de dados, históricos, caches locais, pipelines de execução dos modelos ou dependências de desktop.

As variáveis de ambiente e controles de implantação estão descritos neste documento. Nunca versionar tokens, chaves ou arquivos `.env`.

## Aviso de manutenção do site

`GET /api/site/notice` devolve o aviso em JSON (`active`, `message`, `expiresAt`).
`GET /api/site/notice.js` devolve um script que mostra o aviso num cartão pequeno no
canto inferior esquerdo, com botão de fechar. Para exibir, o site inclui uma vez:

```html
<script src="https://sideral-backend.onrender.com/api/site/notice.js" defer></script>
```

O aviso some sozinho no horário de `SIDERAL_NOTICE_UNTIL`, sem redeploy. Depois disso o
script responde vazio e pode ficar no site para os próximos avisos.
