"""Linha de comando para o agendador (systemd timer / cron).

  investir-ritual          roda o ritual e grava a proposta na memória
  investir-ritual --macro  só atualiza e grava os dados macro do BCB
"""

from __future__ import annotations

import json
import sys

from . import server


def pontuar() -> int:
    """investir-pontuar [AAAA-MM-DD]: calcula a pontuação de renda variável no mercado.sqlite."""
    from datetime import date

    from . import config
    from .analise import adaptador

    data = sys.argv[1] if len(sys.argv) > 1 else date.today().isoformat()
    caminho = config.home() / "mercado.sqlite"
    if not caminho.exists():
        print(json.dumps({"status": "sem-mercado", "erro": f"{caminho} não existe"}, ensure_ascii=False))
        return 2
    n = adaptador.executar(caminho, data)
    print(json.dumps({"status": "ok", "data": data, "ativos_pontuados": n}, ensure_ascii=False))
    return 0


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
