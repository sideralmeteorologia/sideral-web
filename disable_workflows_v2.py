#!/usr/bin/env python3
import re
from pathlib import Path

WORKFLOW_DIR = Path("c:/Users/bryan/Downloads/BREAKOUT/sideral-web/.github/workflows")

# Lista de exceções (não desativar)
# O usuário quer EXETO WRF TESTE, que imagino ser o TESTE.yml ou algum workflow de validação.
EXCEPTIONS = {"TESTE.yml"}

def disable_workflows():
    for f in WORKFLOW_DIR.glob("*.yml"):
        if f.name in EXCEPTIONS:
            print(f"Ignorando (exceção): {f.name}")
            continue

        content = f.read_text(encoding='utf-8')
        lines = content.splitlines()
        new_lines = []
        in_on_block = False
        in_schedule = False

        for line in lines:
            # Detecta o início do bloco 'on:'
            if re.match(r'^on:', line):
                in_on_block = True
                new_lines.append(line)
                continue

            # Se estiver dentro de 'on:', procura por 'schedule:' ou outros triggers
            if in_on_block:
                # Se encontrar uma linha sem indentação, saiu do bloco 'on:'
                if line.strip() and not line.startswith(' '):
                    in_on_block = False
                    in_schedule = False

                # Detecta o início do 'schedule:'
                if in_on_block and re.match(r'^\s+schedule:', line):
                    in_schedule = True
                    new_lines.append("# " + line)
                    continue

                # Se estiver dentro de 'schedule:', comenta as linhas seguintes
                if in_schedule:
                    if re.match(r'^\s+- cron:', line) or re.match(r'^\s+-\s+cron:', line):
                        new_lines.append("# " + line)
                        continue
                    # Se encontrar outro trigger (ex: push:, workflow_dispatch:), sai do schedule
                    if re.match(r'^\s+[a-z_]+:', line):
                        in_schedule = False

            new_lines.append(line)

        new_content = "\n".join(new_lines) + ("\n" if content.endswith("\n") else "")

        if new_content != content:
            f.write_text(new_content, encoding='utf-8')
            print(f"Desativado schedule em: {f.name}")
        else:
            print(f"Nenhuma alteração em: {f.name}")

if __name__ == "__main__":
    disable_workflows()
