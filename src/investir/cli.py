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
    from . import config, execucoes
    from .web.dados import status_rodada

    # Atualizar só o macro não é uma rodada do ritual.
    if "--macro" in sys.argv:
        from datetime import date

        try:
            out = server.macro_atual()
            idade = (date.today() - date.fromisoformat(out["reference_date"])).days
            out["status"] = "ok" if 0 <= idade <= config.load_policy({}).max_data_age_days else "macro_vencido"
        except Exception:
            out = {"status": "falhou", "erro": "Não foi possível atualizar o macro."}
        codigo = {"ok": 0, "macro_vencido": 4, "falhou": 1}[out["status"]]
    else:
        try:
            with execucoes.registrar("ritual") as registro:
                try:
                    out = server.ritual_diario()
                    out = out | {"status": status_rodada(out)}
                except FileNotFoundError:
                    if not config.state_file().exists():
                        out = {"status": "sem-estado", "erro": "Preencha seus dados em /dados."}
                    else:
                        out = {"status": "falhou", "erro": "Arquivo necessário ao ritual indisponível."}
                except Exception:
                    out = {"status": "falhou", "erro": "Não foi possível concluir o ritual."}
                registro.status = out["status"]
            codigo = {"ok": 0, "sem-estado": 2, "incompleto": 3, "macro_vencido": 4,
                      "alerta": 5, "falhou": 1}[out["status"]]
        except Exception:
            out, codigo = {"status": "falhou", "erro": "Não foi possível registrar a execução do ritual."}, 1
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return codigo


if __name__ == "__main__":
    raise SystemExit(main())
