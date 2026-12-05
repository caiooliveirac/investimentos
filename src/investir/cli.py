"""Linha de comando para o agendador (systemd timer / cron).

  investir-ritual          roda o ritual e grava a proposta na memória
  investir-ritual --macro  só atualiza e grava os dados macro do BCB
"""

from __future__ import annotations

import json
import sys

from . import server


def pontuar() -> int:
    """investir-pontuar: calcula notas com a data do último pregão validado."""
    from . import config
    from .analise import adaptador

    if len(sys.argv) > 1:
        out = {"status": "erro", "erro": "a data da nota é definida pelos insumos; não informe uma data"}
    else:
        try:
            out = adaptador.executar(config.home() / "mercado.sqlite")
        except Exception as e:
            out = {"status": "erro", "erro": str(e)}
    print(json.dumps(out, ensure_ascii=False))
    return 1 if out["status"] == "erro" else 0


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
