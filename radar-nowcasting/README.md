# Sideral Radar — piloto PPI-V (Pico do Couto)

Este módulo testa a recuperação de valores de velocidade radial Doppler a partir do PNG PPI-V publicado pelo CPTEC/INPE.

## O que o piloto faz

1. Obtém a imagem PPI-V e a legenda JSON da camada \`decea~picocouto~ppi~ppivr\`.
2. Interpreta a paleta oficial de 20 classes (\`-50\` a \`45\`) da legenda retornada pela API.
3. Converte cada pixel opaco para uma estimativa numérica, projetando a cor entre duas amostras RGB adjacentes da legenda. A escala é preservada com décimos da unidade informada pela legenda.
4. Mantém pixels transparentes ou fora da paleta como \`nodata\`.
5. Publica um JSON independente com a matriz de pixels, estatísticas, hash da imagem, legenda e informações de qualidade.

## Limitação deliberada da primeira etapa

A legenda recebida declara \`unit: null\`, e o endpoint de frame disponibiliza PNG sem metadados de geotransformação no próprio arquivo. Por isso o JSON não afirma m/s e não inventa latitude/longitude. A saída inicial permanece em coordenadas de pixel (\`x\`, \`y\`).

Para gerar latitude/longitude com rigor, ainda precisamos descobrir e validar a geometria/extent oficial do frame: centro do radar em pixels, projeção, orientação e escala/limites espaciais. Só depois esses metadados serão ativados na conversão geográfica.

## Execução local

\`\`\`bash
python -m pip install -r radar-nowcasting/requirements.txt
python radar-nowcasting/ppi_vr.py \\
  --timestamp 202612071610 \\
  --frame-url 'https://nowcasting.cptec.inpe.br/api/v1/paths/frames/radar/decea~picocouto~ppi~ppivr/202612071610/full?v=3840203563&r=6b16ddcc' \\
  --output output/ppi_vr_202612071610.json
\`\`\`

Modo de teste offline com PNG local e legenda:

\`\`\`bash
python radar-nowcasting/ppi_vr.py \\
  --timestamp 202612071610 \\
  --image caminho/para/frame.png \\
  --legend-file radar-nowcasting/tests/fixtures/legend.json \\
  --output output/ppi_vr_202612071610.json
\`\`\`

## GitHub Actions

O workflow \`.github/workflows/radar-nowcasting-ppi-vr-pilot.yml\` executa testes unitários e, no push do piloto, processa o frame de referência enviado na conversa. Também oferece \`workflow_dispatch\` para processar outro horário/URL. O JSON é publicado em GitHub Release e em branch raw com CORS para leitura pelo navegador.

O produto é identificado explicitamente como \`image_derived_estimate_not_raw_doppler_gates\`; não equivale aos bins Doppler originais do radar.
