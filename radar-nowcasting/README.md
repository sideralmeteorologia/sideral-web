# Sideral Radar — piloto PPI-V Pico do Couto (PNG + BIN)

O piloto baixa o frame PPI-V do CPTEC/INPE, digitaliza as cores da legenda para uma grade binária e publica dois produtos sincronizados:

- `ppi_vr_<timestamp>.bin`: matriz polar int16 little-endian: 360 azimutes (0° norte, sentido horário) × gates radiais.
- `ppi_vr_<timestamp>.png`: visualização cartográfica com fundo Esri World Imagery, limites administrativos OpenStreetMap quando disponíveis, marcador do radar, horário e barra de cores da legenda CPTEC.

A PNG é uma prévia visual, não uma captura copiada do Previsão Masters. O estilo segue a referência enviada, mas não reproduz recursos proprietários nem adiciona estações que não tenham uma fonte identificada.

## Formato SIDERAL-RADAR-BIN v2

O arquivo contém um cabeçalho fixo de 80 bytes (`<8sHHIIiBBBB16s16s4sHHff4s`), seguido de uma matriz de valores inteiros de 16 bits em little-endian, organizada por linhas (row-major): linha = azimute, coluna = gate.

| Campo | Tipo | Descrição |
|---|---|---|
| magic | 8 bytes | `SRADVR02` |
| version | uint16 | 2 |
| headerBytes | uint16 | 80 |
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
| azimuths | uint16 | 360 |
| gates | uint16 | número de gates (= width) |
| rangeMaxKm | float32 | 250 (provisório) |
| gateSpacingKm | float32 | rangeMaxKm / gates |
| reserved2 | 4 bytes | reservado |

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
- `COMPOSTA` e `CREF`: máximo da refletividade entre os níveis disponíveis (mesma grade, dois nomes por compatibilidade).
- `ET`: topo de eco de 18 dBZ. Pega o nível mais alto com eco e interpola linearmente até o limiar quando o nível de cima tem dado; sem dado acima, fica no nível (limite inferior).
- `VIL`: VIL parcial (Greene & Clark 1972), integrado apenas entre as altitudes CAPPI fornecidas (normalmente 2–16 km), com Z limitado a 56 dBZ para não inflar em granizo.
- `VILD`: VIL parcial dividido pela altura do echo top (kg/m² ÷ km = g/m³).
- `RR`: Z-R no nível CAPPI mais baixo com dado em cada pixel, Z limitado a 53 dBZ e taxa 0 abaixo de 10 dBZ. Marshall–Palmer (Z=200R^1,6) em geral; Rosenfeld tropical (Z=250R^1,2) em Natal, Maceió e Salvador. Não representa precipitação de superfície calibrada.
- `MESH` e `POSH`: Witt et al. (1998). As isotermas de 0 °C e −20 °C vêm de `--isotherms` / variável `RADAR_ISOTHERMS` (ex.: `natal=4.8:8.3,cangucu=3.6:6.6`); sem valor, usam 4 e 7 km e o produto fica marcado como "isotermas assumidas". A mesma tempestade varia ~40 pontos de POSH entre 3 e 4,8 km de 0 °C, então o valor por radar importa.

Mapas (`*_mapa.png`, `radar_map.py`): 1400×815, fundo escuro, municípios (IBGE), estados, países e províncias vizinhas (Natural Earth), radares vizinhos na mesma vista, escala horizontal no topo e horário em BRT e UTC. São gerados para COMPOSTA, Z_02KM, Z_03KM, VIL, ET, MESH, POSH e RR. A paleta é própria da Sideral. Os limites ficam em `data/boundaries.npz`, gerado por `scripts/build_radar_boundaries.py`; nada é baixado na hora de renderizar. Os PNG sem `_mapa` continuam transparentes, para sobreposição no site.

O workflow roda a cada 30 minutos (`13,43 * * * *`), publica só se pelo menos 5 radares (configurável) forem processados e sobe os arquivos novos antes de apagar os antigos.

O INPE já entrega CAPPI como grade cartesiana, portanto o NetCDF é lido com xarray. Py-ART fornece a paleta NWS de refletividade nas imagens e é a base para futura ingestão de volumes polares nativos. Os produtos não são apresentados como momentos polarimétricos. W, ZDR, CC, KDP, PHIDP, HID, HHC e D0 permanecem pendentes até existirem os dados instrumentais correspondentes.

O BIN usa o formato `SRGRID01`, cabeçalho fixo de 136 bytes e matriz float32 little-endian, com timestamp UTC, radar, produto, unidade, estado e limites geográficos. O campo de estado tem 8 bytes: os valores gravados são `OBSERVED`, `DERIVED` e `ESTIMATE` (de "ESTIMATED"). Os limites lat/lon são os centros das células das bordas, não as bordas. A linha 0 corresponde ao primeiro valor de latitude do NetCDF; o resumo do lote informa `latAscending`. Cada PNG identifica produto, radar, horário, unidade e metodologia.

## Diagnósticos Doppler experimentais (`doppler_products.py`)

Derivados da PPI-V digitalizada, sem dealiasing; não usar operacionalmente.
- `VROT`: metade da diferença de velocidade entre os azimutes vizinhos, (V(az+1) − V(az−1))/2.
- `SHEAR`: derivada azimutal da velocidade por km.
- `DIVERGENCIA`: dVr/dr + Vr/r, calculada só onde os dois gates vizinhos têm dado.
- `NROT`: |shear| dividido pelo percentil 99 da própria varredura; é relativo à cena e não é o NROT do WSR-88D.
