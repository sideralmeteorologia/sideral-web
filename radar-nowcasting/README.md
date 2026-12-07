# Sideral Radar — piloto PPI-V (Pico do Couto)

Este módulo testa a recuperação de valores de velocidade radial Doppler a partir do PNG PPI-V publicado pelo CPTEC/INPE.

## O que o piloto faz

1. Obtém a imagem PPI-V e a legenda JSON da camada `decea~picocouto~ppi~ppivr`.
2. Interpreta a paleta de 20 classes fornecida pela API (valores de -50 a 45).
3. Converte cada pixel opaco para uma estimativa numérica, projetando sua cor entre duas amostras RGB adjacentes da legenda. A matriz armazena décimos da unidade informada pela legenda.
4. Mantém pixels transparentes ou fora da paleta como nodata.
5. Gera JSON com matriz em coordenadas de pixel, estatísticas, hash da imagem, legenda e indicadores de qualidade.

## Limitações da primeira etapa

A legenda recebida declara `unit: null`. Portanto, o sistema não afirma que os valores estejam em m/s.

O frame PNG não fornece, por si só, centro em pixels, projeção ou extensão geográfica. Por isso, latitude/longitude não são inventadas: o JSON declara `georeferencing.status = not_calibrated`.

Para gerar coordenadas geográficas, precisamos obter e validar a geometria oficial do frame: posição do centro do radar na imagem, projeção, orientação e alcance/extent.

O resultado é uma digitalização aproximada da imagem publicada, não os bins Doppler originais.

## Execução local

Instale as dependências:

    python -m pip install -r radar-nowcasting/requirements.txt

Com uma imagem online:

    python radar-nowcasting/ppi_vr.py --timestamp 202612071610 --frame-url "URL_DO_FRAME" --output output/ppi_vr.json

Com PNG e legenda locais:

    python radar-nowcasting/ppi_vr.py --timestamp 202612071610 --image frame.png --legend-file radar-nowcasting/tests/fixtures/legend.json --output output/ppi_vr.json

## GitHub Actions

O workflow .github/workflows/radar-nowcasting-ppi-vr-pilot.yml executa testes e processa o frame de referência. Também oferece workflow_dispatch para outro horário/URL.

O JSON individual é publicado na Release sideral-data-radar-ppi-vr-latest e na branch raw de mesmo nome para leitura pelo navegador.

