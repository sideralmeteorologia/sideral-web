# SUL 4 km — piloto ICON

O piloto temporário usa ICON como condição atmosférica e WRF1 (ciclo do próprio dia). O WPS ainda baixa GFS somente como auxiliar de solo/superfície; esse auxiliar não substitui os campos atmosféricos ICON.

O executor ICON e os selecionadores ficam em `icon/`; os scripts segmentados, pós-processamento e validação ficam em `shared/`. Os diagnósticos severos usam o núcleo único de `runners/shared/extract_wrf_severe_core.py`.
