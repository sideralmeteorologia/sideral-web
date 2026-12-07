# Sideral Radar — piloto PPI-V Pico do Couto (PNG + BIN)

O piloto baixa o frame PPI-V do CPTEC/INPE, digitaliza as cores da legenda para uma grade binária e publica dois produtos sincronizados:

- `ppi_vr_<timestamp>.bin`: matriz polar int16 little-endian: 360 azimutes (0° norte, sentido horário) × gates radiais.
- `ppi_vr_<timestamp>.png`: visualização cartográfica com fundo Esri World Imagery, limites administrativos OpenStreetMap quando disponíveis, marcador do radar, horário e barra de cores da legenda CPTEC.

A PNG é uma prévia visual, não uma captura copiada do Previsão Masters. O estilo segue a referência enviada, mas não reproduz recursos proprietários nem adiciona estações que não tenham uma fonte identificada.

## Formato SIDERAL-RADAR-BIN v2

O arquivo contém um cabeçalho fixo de 80 bytes, seguido de uma matriz de valores inteiros de 16 bits em little-endian, organizada por linhas (row-major).

| Campo | Tipo | Descrição |
|---|---|---|
| magic | 8 bytes | `SRADVR02` |
| version | uint16 | versão 1 |
| headerBytes | uint16 | 64 |
| width | uint32 | colunas |
| height | uint32 | linhas |
| nodata | int32 | -32768 |
| dtypeCode | uint8 | 1 = int16 little-endian |
| valueScale | uint8 | 10; dividir os valores por 10 |
| unitCode | uint8 | 0 = unidade não informada pela legenda |
| flags | uint8 | reservado |
| timestamp | 16 bytes | YYYYMMDDHHMM em UTC |
| station | 16 bytes | PICO_DO_COUTO |
| reserved | 4 bytes | reservado |

Depois do cabeçalho há exatamente `360 * gates * 2` bytes. O valor -32768 representa pixel sem dado. O BIN permanece em coordenadas de pixel e não contém latitude/longitude calibradas.

## Como a PNG é montada

- Fundo: Esri World Imagery.
- Referência cartográfica: tiles transparentes Esri World Boundaries and Places (limites administrativos e nomes de lugares), sobre o satélite.
- Limites administrativos adicionais: relações do OpenStreetMap via Overpass, quando o serviço responde.
- Radar: PNG PPI-V original do CPTEC/INPE, sobreposto com transparência.
- Marcador: coordenada publicada do Pico do Couto.
- Legenda: cores e valores da própria legenda CPTEC, sem alterar nem inventar unidade.

**Atenção à geometria: o BIN agora contém 360 azimutes e gates radiais amostrados bilinearmente a partir do PPI PNG. Esses gates são amostras derivadas da imagem, não gates Doppler nativos; a resolução radial depende dos pixels do frame. A varredura identificada é a primeira elevação, mas o ângulo em graus não é fornecido pelo endpoint atual. Super-resolução nativa não é inferida nem inventada.\n\nAtenção à georreferência:** o frame PNG do CPTEC usado neste piloto não fornece a transformação geográfica da grade. Para tornar a visualização cartográfica útil, o renderizador usa provisoriamente o centro publicado do radar (22,450° S; 43,297° W) e 250 km de alcance quantitativo publicado para o Pico do Couto. Esse alinhamento ainda não foi validado contra coordenadas de gates ou arquivo de volume bruto. A PNG contém essa limitação nos metadados e no rodapé.

A legenda consultada pelo runner informa `unit: null`; portanto, o produto não rotula os valores como m/s. Não confundir esta digitalização de pixels com os bins/gates originais ou com variáveis derivadas de um volume Doppler nativo.

## Execução local

    python -m pip install -r radar-nowcasting/requirements.txt
    python radar-nowcasting/ppi_vr.py --timestamp 202612071710 --frame-url "URL_DO_FRAME" --output output/ppi_vr_202612071710.bin --png-output output/ppi_vr_202612071710.png

Modo de teste com imagem e legenda locais:

    python radar-nowcasting/ppi_vr.py --timestamp 202612071710 --image frame.png --legend-file radar-nowcasting/tests/fixtures/legend.json --output output/ppi_vr_202612071710.bin --png-output output/ppi_vr_202612071710.png

Os testes da renderização usam mapa-base offline para não depender de chamadas externas.

## Publicação

A GitHub Release `sideral-data-radar-ppi-vr-latest` publica o par PNG + BIN mais recente. A branch raw com o mesmo nome contém os dois arquivos em `assets/`. Não é publicado JSON como produto.


## Motor de produtos CAPPI (Py-ART + xarray)

O workflow `.github/workflows/radar-nowcasting-products.yml` consulta a coleção STAC do INPE `br-weather-radar-cappi-1`, baixa o asset multinível `cappi15l` e gera BIN + PNG por produto.

Produtos gerados:
- `Z_02KM` até o último nível disponível: refletividade observada em cada altitude CAPPI.
- `CREF`: máximo da refletividade entre os níveis disponíveis.
- `ET`: echo top estimado com limiar de 18 dBZ e resolução vertical de 1 km.
- `VIL`: VIL parcial, integrado apenas entre as altitudes CAPPI fornecidas (normalmente 2–16 km).
- `VILD`: VIL parcial dividido pela altura do echo top.
- `RR`: estimativa Marshall–Palmer calculada com o CAPPI mais próximo de 3 km; não representa precipitação de superfície calibrada.

O INPE já entrega CAPPI como grade cartesiana, portanto o NetCDF é lido com xarray. Py-ART fornece a paleta NWS de refletividade nas imagens e é a base para futura ingestão de volumes polares nativos. Os produtos não são apresentados como momentos polarimétricos. W, ZDR, CC, KDP, PHIDP, HID, HHC e D0 permanecem pendentes até existirem os dados instrumentais correspondentes.

O BIN usa o formato `SRGRID01`, cabeçalho fixo de 136 bytes e matriz float32 little-endian, com timestamp UTC, radar, produto, unidade, estado OBSERVED/DERIVED/ESTIMATED e limites geográficos. Cada PNG identifica produto, radar, horário, unidade e metodologia.
