# Verificações do backend V3 — 18/11/2026

## Proxy de arquivos publicados

O servidor V3 registra `/api/data/<source>/<branch>/<path>` e encaminha o pedido através de `backend/v3/data_proxy.py`. As fontes/branches permanecem validadas no backend; o navegador não precisa conhecer o endereço de origem dos arquivos.

Rotas de publicação globais verificadas:

- `global/multimodels-data/catalog.json`
- `global/nwp-data/data/cmc_gdps/south_america/manifest.json`

As duas resolvem para as branches de dados configuradas. Os arquivos foram localizados nas publicações de origem no momento da auditoria.

## Satélite CPTEC

As rotas usadas pela página (`geojson-products/catalog`, `geojson-products/payloads`, `products/times` e quadros de satélite) estão registradas e validadas por allowlist. O gateway tem cache, deduplicação e limites de tamanho, e agora repete até duas vezes depois da primeira tentativa quando ocorre uma falha transitória de conexão.

A disponibilidade final dos produtos de imagem depende do serviço externo de dados. O backend não inventa ou substitui quadros ausentes.

## Testes

Execute na raiz do backend:

```bash
python -m py_compile server.py server_legacy.py
python -m unittest discover -s tests -v
```

A suíte incluída contém 10 testes, incluindo testes HTTP locais da rota `/api/data`, resolução das duas publicações globais e allowlist/retentativa da API de satélite. Não faz chamadas reais aos serviços externos.
