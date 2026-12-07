# Sideral Radar — piloto binário PPI-V (Pico do Couto)

O runner publica um arquivo binário `.bin`, não JSON, com uma grade compacta de velocidades radiais aproximadas extraídas da imagem PPI-V do CPTEC/INPE.

## Formato SIDERAL-RADAR-BIN v1

O arquivo contém um cabeçalho fixo de 64 bytes, seguido de uma matriz de valores inteiros de 16 bits em little-endian, organizada por linhas (row-major).

| Campo | Tipo | Descrição |
|---|---|---|
| magic | 8 bytes | `SRADVR01` |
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

Depois do cabeçalho há exatamente `width * height * 2` bytes. O valor -32768 representa pixel sem dado. O bin contém a grade em coordenadas de pixel; não contém latitude/longitude até a geometria oficial do frame ser calibrada.

## Limitações científicas

A legenda CPTEC fornecida retorna `unit: null`, então não assumimos m/s. O produto é uma digitalização aproximada de PNG, e não os bins/gates Doppler originais do radar. Para dados nativos de gate é necessário obter o volume bruto do radar em formato disponibilizado pelo operador.

## Execução local

    python -m pip install -r radar-nowcasting/requirements.txt
    python radar-nowcasting/ppi_vr.py --timestamp 202612071610 --frame-url "URL_DO_FRAME" --output output/ppi_vr_202612071610.bin

Modo de teste com imagem e legenda locais:

    python radar-nowcasting/ppi_vr.py --timestamp 202612071610 --image frame.png --legend-file radar-nowcasting/tests/fixtures/legend.json --output output/ppi_vr_202612071610.bin

## Publicação

O workflow publica somente o ativo de dados `.bin` na GitHub Release `sideral-data-radar-ppi-vr-latest` e diretamente em `assets/` na branch raw de mesmo nome. O navegador lê o arquivo como `ArrayBuffer` e interpreta os 64 bytes de cabeçalho.
