"""Linha de comando para o agendador (systemd timer / cron).

  investir-ritual          roda o ritual e grava a proposta na memória
  investir-ritual --macro  só atualiza e grava os dados macro do BCB
"""

from __future__ import annotations

import json
import sys

from . import server


def main() -> int:
    try:
        if "--macro" in sys.argv:
            out = server.macro_atual()
        else:
            out = server.ritual_diario()
    except FileNotFoundError as e:
        print(json.dumps({"status": "sem-estado", "erro": str(e)}, ensure_ascii=False))
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
