# Publicação de dados meteorológicos para o navegador

Cada workflow de produto publica sua saída final como GitHub Release pública e como espelho raw por produto. O endpoint raw é o destino recomendado para JavaScript `fetch()`, pois oferece CORS sem token.

## Descobrir produtos

```js
const response = await fetch(
  "https://api.github.com/repos/sideralmeteorologia/sideral-web/releases?per_page=100"
);
if (!response.ok) throw new Error(`GitHub API: ${response.status}`);
const releases = await response.json();

const products = releases
  .filter(release => /^sideral-data-.+-latest$/.test(release.tag_name))
  .map(release => ({ tag: release.tag_name, releaseUrl: release.html_url }));
```

Use o Release principal, cuja tag termina em `-latest`. Releases `-part-002`, `-part-003` etc. são partes do mesmo produto e são indexadas no manifesto principal.

## Obter manifesto e JSON individual

```js
const tag = "sideral-data-global-nwp-latest"; // ou sideral-data-multimodels-025-latest
const manifestUrl =
  `https://raw.githubusercontent.com/sideralmeteorologia/sideral-web/${tag}/manifest.json`;

const response = await fetch(manifestUrl, { cache: "no-cache" });
if (!response.ok) throw new Error(`Manifesto indisponível: HTTP ${response.status}`);
const manifest = await response.json();

// Para global-nwp, veja a seção "Exceção: global-nwp" (só .json.gz).
const file = manifest.files.find(item => item.path.endsWith(".json"));
if (!file) throw new Error("JSON não encontrado no manifesto");
const part = [...file.parts].sort((a, b) => a.part - b.part)[0];

if (file.parts.length === 1) {
  const jsonResponse = await fetch(part.url);
  if (!jsonResponse.ok) throw new Error(`JSON indisponível: HTTP ${jsonResponse.status}`);
  const data = await jsonResponse.json();
  console.log(data);
}
```

Para arquivos divididos, baixe as partes em ordem e concatene os bytes antes de decodificar UTF-8:

```js
async function fetchModelFile(file) {
  const chunks = await Promise.all(
    [...file.parts].sort((a, b) => a.part - b.part).map(async part => {
      const response = await fetch(part.url);
      if (!response.ok) throw new Error(`Download falhou: ${part.name}`);
      return new Uint8Array(await response.arrayBuffer());
    })
  );
  const size = chunks.reduce((total, chunk) => total + chunk.byteLength, 0);
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return JSON.parse(new TextDecoder("utf-8").decode(bytes));
}
```

## Grandes publicações NWP

O publicador divide os ativos em várias GitHub Releases, com até 850 ativos por Release. O manifesto principal inclui:

- `releaseShards`: tags e URLs de todas as Releases;
- `rawShards`: branches raw de dados e os manifestos publicados nelas;
- `files`: arquivo lógico, SHA-256, tamanho, MIME type e partes;
- `parts[].url`: URL raw com CORS para leitura no navegador;
- `parts[].releaseUrl`: URL do ativo correspondente na Release;
- `parts[].releaseTag` e `parts[].rawBranch`: localização da parte.

Quando a entrada contém `.json.gz`, o publicador preserva o original e também publica uma cópia `.json` descompactada para `response.json()`/ `JSON.parse()`. NetCDF, GRIB, NPZ, CSV, Parquet e imagens são preservados nas extensões de origem.

### Exceção: `global-nwp`

O produto `sideral-data-global-nwp-latest` publica cerca de 2,3 mil arquivos por rodada. Para caber no GitHub:

- **sem cópia `.json`**: só existem os `.json.gz`, que devem ser descompactados no navegador;
- **dados só no espelho raw**: a Release contém apenas `manifest.json`; `parts[].releaseUrl`/`releaseTag` não existem e `releaseShards` tem uma entrada. Use sempre `parts[].url`;
- **lista padrão de variáveis**: T2m, Td2m/UR2m, vento 10 m, rajada, PNMM, precipitação, CAPE e nebulosidade total; T, vento, geopotencial e UR em 850/500/250 hPa; probabilidades de ensemble (ECMWF EP, GEPS) são mantidas;
- **regiões**: `south_america` e `south_pacific` (160W–70W). As sub-regiões do Brasil/Argentina são recortes de `south_america` feitos no cliente.

```js
async function fetchGzipJson(file) {
  const parts = [...file.parts].sort((a, b) => a.part - b.part);
  const blobs = await Promise.all(parts.map(async part => {
    const response = await fetch(part.url);
    if (!response.ok) throw new Error(`Download falhou: ${part.name}`);
    return response.blob();
  }));
  const stream = new Blob(blobs).stream().pipeThrough(new DecompressionStream("gzip"));
  return JSON.parse(await new Response(stream).text());
}

const file = manifest.files.find(item => item.path.endsWith("/forecast/F024.json.gz"));
const data = await fetchGzipJson(file);
```

Cada parte tem até 45 MiB. O espelho raw é distribuído em branches limitadas por volume, em vez de empurrar todos os arquivos NWP em um único commit. Cada branch contém um manifesto completo; cada `parts[].url` aponta para a branch que guarda a parte.

## SIDERAL MULTIMODELS 0.25°

O produto `multimodels-025` publica um JSON por variável e lead, com grade global 721 × 1440, passo de 0,25°, valores ausentes como `null` e matrizes de consenso/diagnóstico. Os JSONs podem ser consumidos separadamente; não existe mais motor YAML único ou payload Base64.
