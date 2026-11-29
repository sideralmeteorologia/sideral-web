#!/usr/bin/env python3
import re
from pathlib import Path

WORKFLOW_DIR = Path("c:/Users/bryan/Downloads/BREAKOUT/sideral-web/.github/workflows")

# Lista de exceções (não desativar)
EXCEPTIONS = {"TESTE.yml"}

def disable_workflows():
    for f in WORKFLOW_DIR.glob("*.yml"):
        if f.name in EXCEPTIONS:
            print(f"Ignorando (exceção): {f.name}")
            continue

        content = f.read_text(encoding='utf-8')

        # Procura pelo bloco 'schedule' e comenta
        if 'schedule:' in content:
            # Comenta o bloco schedule e tudo abaixo dele que for indentado
            new_content = re.sub(r'(schedule:.*?)(?=\n[ \t]*[a-zA-Z]|$)', r'# \1', content, flags=re.DOTALL)

            # Garante que o comentário cubra as entradas cron
            new_content = new_content.replace('schedule:', '# schedule:')
            new_content = new_content.replace('  - cron:', '#   - cron:')

            if new_content != content:
                f.write_text(new_content, encoding='utf-8')
                print(f"Desativado schedule em: {f.name}")
            else:
                print(f"Schedule não encontrado ou já desativado: {f.name}")
        else:
            print(f"Sem schedule: {f.name}")

if __name__ == "__main__":
    disable_workflows()
