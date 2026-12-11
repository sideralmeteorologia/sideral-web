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

- `ET30`, `ET50`: topo de eco com limiares de 30 e 50 dBZ (mesma interpolação do ET). 0 = sem eco nesse limiar.
- `H45`: altura do eco de 45 dBZ (km), indicador de granizo.
- `POH`: probabilidade de granizo (%), tabela do WSR-88D (Witt et al. 1998, de Waldvogel et al. 1979) com ΔH = H45 − altura da isoterma de 0 °C. Usa as mesmas isotermas do MESH/POSH e herda a mesma ressalva quando elas são assumidas.
- `LCR_BAIXA`, `LCR_MEDIA`, `LCR_ALTA`: refletividade máxima nas camadas do NEXRAD (até 7,3 km; 7,3–10,1 km; acima de 10,1 km), usando os níveis CAPPI de 1 km.
- `CHUVA_1H`, `CHUVA_24H` (mm): soma da taxa Z-R de cada scan pelo tempo que ele representa (intervalo até o scan anterior, no máximo 15 min). Lacunas maiores ficam sem cobertura, não são preenchidas; a fração coberta da janela sai em `timeCoverage` e no título do mapa quando é menor que 90%. Os `cappi15l` ficam em cache entre execuções (`actions/cache`), então só os scans novos são baixados. Não é chuva de pluviômetro.

Esses nove produtos vão para a branch raw `sideral-data-radar-products-latest`. A release continua com o conjunto anterior para não ultrapassar o limite de uploads do GitHub.

Melhorias de confiança:
- Isotermas reais: `isotherms.py` lê a sondagem ECMWF IFS 0,25° da Sideral (branch `sideral-data-sondagens-ecmwf-ifs-latest`, formato SND1) por faixa de bytes e tira as alturas de 0 °C (cruzamento mais alto) e −20 °C no ponto e no horário (±3 h) mais próximos de cada radar. MESH, POSH e POH passam a usar esses valores; `RADAR_ISOTHERMS` ainda tem prioridade, e sem sondagem voltam os 4/7 km assumidos e marcados. Alturas em km acima do nível do mar.
- Chuva: classificação convectiva/estratiforme de Steiner, Houze & Yuter (1995) no nível mais baixo; Z-R convectiva Z=300R^1,4 (tropical Z=250R^1,2 em Natal, Maceió e Salvador) e estratiforme Z=200R^1,6. Eco de 15–20 dBZ só conta como chuva se tiver ≥ 15 dBZ em pelo menos dois níveis (ar claro é raso).
- Pluviômetros: `gauges.py` busca CEMADEN/ANA/INMET no backend Sideral e calcula o viés médio (soma pluviômetro ÷ soma radar, média 3×3, 10–200 km do radar, os dois ≥ 1 mm em 24 h ou ≥ 0,5 mm em 1 h). O ajuste só é aplicado com ≥ 5 pares e se a validação cruzada deixa-um-fora reduzir o erro médio. O viés de 1 h também corrige o RR. O resultado vai em `gaugeAdjustment`.
- VILD: só onde VIL ≥ 1 kg/m² e ET ≥ 3 km; fora disso 0.

Controle de qualidade (`quality_control`), aplicado a cada scan antes de qualquer produto, inclusive nos scans do acumulado. O `cappi15l` do INPE chega sem filtro de ruído:
- Interferência: azimutes de 1° em que o eco cobre ≥15% do raio e pelo menos 12 pontos percentuais (e 3×) acima dos azimutes vizinhos são removidos em todos os níveis, junto com o azimute de cada lado. São os traços retos que saem do radar (Salvador, Maceió, Macaé).
- Speckle: em cada nível, pixel com dado e menos de 8 vizinhos com dado na janela 5×5 é removido.
- Granizo: `H45` e `ET50` exigem eco ≥ 30 dBZ abaixo de 7,3 km na mesma coluna; núcleo forte só em altura é tratado como ruído. `POH` herda essa regra.
- Chuva: taxa 0 abaixo de 15 dBZ, para ar claro e eco fraco não virarem chuva acumulada.
- Idade: scan com mais de 90 min (`RADAR_MAX_AGE_MIN`) não é publicado como atual; o radar aparece como falha no resumo.

As estatísticas do filtro saem no resumo do lote (`source.qualityControl`).

Limite da fonte: o INPE publica só CAPPI (`cappi15l`, 15 níveis, e `cappi3km`), na mesma grade cartesiana de 500×500 pontos a 1 km. Não há varreduras PPI, ângulos de elevação nem momentos Doppler/dual-pol. Por isso não existe super-resolução, velocidade, largura espectral, ZDR, CC, KDP ou classificação de hidrometeoros a partir dessa fonte.

Modo polar dos mapas (padrão; `polar=False` desliga): mesma ideia do shader `RADAR_VALUE_FS` do site. Cada pixel recebe, por amostragem NEAREST, o valor da grade no centro da sua célula polar de 0,5° × 1 km em volta do radar, com o visual "blocado" de setores radiais do NEXRAD. É só desenho: a fonte continua sendo o CAPPI cartesiano de 1 km, e o rodapé diz "Polar 0,5° · reamostrado do CAPPI 1 km". Não é rotulado como Super-Resolution, que no NEXRAD é um dado medido a 0,5° × 250 m. O gate fica em 1 km (o espaçamento da fonte); `POLAR_GATE_KM` muda isso.

Nos mapas, produto derivado com dado e valor 0 (sem chuva, granizo ou eco) aparece em cinza, mostrando a cobertura do radar; valores acima de 0 usam a escala de cores. Nos diagnósticos Doppler, o 0 é cinza e as cores crescem com o módulo.

Mapas (`*_mapa.png`, `radar_map.py`): 1400×815, fundo escuro, municípios (IBGE), estados, países e províncias vizinhas (Natural Earth), radares vizinhos na mesma vista, escala horizontal no topo e horário em BRT e UTC. São gerados para COMPOSTA, Z_02KM, Z_03KM, VIL, ET, MESH, POSH e RR. A paleta é própria da Sideral. Os limites ficam em `data/boundaries.npz`, gerado por `scripts/build_radar_boundaries.py`; nada é baixado na hora de renderizar. Os PNG sem `_mapa` continuam transparentes, para sobreposição no site.

O workflow roda a cada 30 minutos (`13,43 * * * *`), publica só se pelo menos 5 radares (configurável) forem processados e sobe os arquivos novos antes de apagar os antigos.

O INPE já entrega CAPPI como grade cartesiana, portanto o NetCDF é lido com xarray. Py-ART fornece a paleta NWS de refletividade nas imagens e é a base para futura ingestão de volumes polares nativos. Os produtos não são apresentados como momentos polarimétricos. W, ZDR, CC, KDP, PHIDP, HID, HHC e D0 permanecem pendentes até existirem os dados instrumentais correspondentes.

O BIN usa o formato `SRGRID01`, cabeçalho fixo de 136 bytes e matriz float32 little-endian, com timestamp UTC, radar, produto, unidade, estado e limites geográficos. O campo de estado tem 8 bytes: os valores gravados são `OBSERVED`, `DERIVED` e `ESTIMATE` (de "ESTIMATED"). Os limites lat/lon são os centros das células das bordas, não as bordas. A linha 0 corresponde ao primeiro valor de latitude do NetCDF; o resumo do lote informa `latAscending`. Cada PNG identifica produto, radar, horário, unidade e metodologia.

## Geometria do PPI-V (`ppi_vr.py`)

O frame PPI-V da 1ª elevação vem do nowcasting do CPTEC, em m/s. O workflow lê no catálogo do CPTEC os limites geográficos do frame (`bounds`) e passa `--bounds oeste,sul,leste,norte`. Com eles, a imagem é tratada como Web Mercator: o centro do radar é o centro do frame, cada gate fica na distância e no azimute reais (destino esférico), o alcance é a menor distância do centro à borda e o espaçamento dos gates é o tamanho do pixel no centro. A amostragem é por vizinho mais próximo, sem misturar cores da legenda. Sem `bounds`, vale o círculo de 250 km assumido e o BIN registra `rangeAssumed`.

## Diagnósticos Doppler experimentais (`doppler_products.py`)

Derivados da PPI-V digitalizada, sem dealiasing; não usar operacionalmente.
- `VROT`: metade da diferença de velocidade entre os azimutes vizinhos, (V(az+1) − V(az−1))/2.
- `SHEAR`: derivada azimutal da velocidade por km.
- `DIVERGENCIA`: dVr/dr + Vr/r, calculada só onde os dois gates vizinhos têm dado.
- `NROT`: |shear| dividido pelo percentil 99 da própria varredura; é relativo à cena e não é o NROT do WSR-88D.
