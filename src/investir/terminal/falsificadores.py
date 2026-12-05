"""Condições mensuráveis com checagens históricas só de acréscimo."""

import calendar
import json
import operator
import re
from contextlib import ExitStack
from datetime import date

from ..teses.evidencia import Dados
from ..teses.modelo import hash_conteudo
from .banco import agora, gravar
from .modelo import Falsificador, Lacuna
from . import lacunas

OPERADORES = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}


def registrar(c, f: Falsificador, autor: str):
    d = f.model_dump(mode="json")
    id_ = "x" + hash_conteudo({k: d[k] for k in ("sujeito", "medida", "checar_ate", "ticker", "emissor")})[:15]
    with gravar(c):
        c.execute(
            """INSERT OR IGNORE INTO falsificadores VALUES (
                :id,:sujeito,:descricao,:medida,:ticker,:emissor,:checar_ate,:autor,:ts)""",
            d | {"id": id_, "autor": autor, "ts": agora(), "medida": json.dumps(d["medida"])},
        )
    return id_


def listar(c, sujeitos, em):
    out = []
    for r in c.execute("SELECT * FROM falsificadores ORDER BY id"):
        if r["sujeito"] not in sujeitos:
            continue
        checagem = c.execute(
            """SELECT falsificador,ts,em,valor,cumpriu,ref,detalhe FROM falsificadores_checagens WHERE falsificador=? AND em<=?
               ORDER BY em DESC,id DESC LIMIT 1""", (r["id"], em.isoformat()),
        ).fetchone()
        out.append(dict(r) | {"medida": json.loads(r["medida"]),
                              "ultima_checagem": dict(checagem) if checagem else None})
    return out


def _data_leitura(valor: str | None) -> date | None:
    """Aceita AAAA-MM-DD, AAAA-MM ou AAAAMM (CDA); data inválida vira ausência de dado."""
    if not valor:
        return None
    txt = str(valor).strip()
    try:
        return date.fromisoformat(txt)
    except ValueError:
        m = re.fullmatch(r"(\d{4})-?(\d{2})", txt)
        if not m:
            return None
        ano, mes = int(m[1]), int(m[2])
        if not 1 <= mes <= 12:
            return None
        return date(ano, mes, calendar.monthrange(ano, mes)[1])


def checar(c, dados=None, hoje=None, sujeito=None):
    hoje = hoje or date.today()
    out = []
    with gravar(c), ExitStack() as recursos:
        if dados is None:
            dados = Dados(hoje=hoje)
            for conexao in (dados.mercado, dados.pesquisa, dados.radar):
                if conexao is not None:
                    recursos.callback(conexao.close)
        rows = c.execute(
            """SELECT x.* FROM falsificadores x WHERE x.checar_ate<=? AND (? IS NULL OR x.sujeito=?)
               AND NOT EXISTS (SELECT 1 FROM falsificadores_checagens v
                   WHERE v.falsificador=x.id AND v.em=?) ORDER BY x.id""",
            (hoje.isoformat(), sujeito, sujeito, hoje.isoformat()),
        )
        for r in rows:
            f = Falsificador.model_validate({k: r[k] for k in Falsificador.model_fields if k != "medida"}
                                            | {"medida": json.loads(r["medida"])})
            leitura = dados.ler(f.medida, f.ticker or "", f.emissor)
            data_l = _data_leitura(leitura.data) if leitura else None
            if leitura and (data_l is None or data_l > hoje):
                leitura = None
            valor = leitura.valor if leitura else None
            cumpriu = OPERADORES[f.medida.operador](valor, f.medida.limiar) if leitura else None
            ref = f"{leitura.fonte} · {leitura.data}" if leitura else None
            detalhe = "" if leitura else "sem dado disponível para a data"
            c.execute(
                """INSERT INTO falsificadores_checagens(falsificador,ts,em,valor,cumpriu,ref,detalhe)
                   VALUES (?,?,?,?,?,?,?)""",
                (r["id"], agora(), hoje.isoformat(), valor, cumpriu, ref, detalhe),
            )
            if leitura is None:
                lacunas.registrar(c, Lacuna(
                    sujeito=f.sujeito, pergunta=f"Onde obter {f.medida.metrica} para {f.ticker or f.emissor}?",
                    por_que_importa="A condição de invalidação depende da série.",
                    fonte_candidata=("sec" if (f.emissor or "").startswith("sec:") else "cvm")
                    if f.medida.metrica.startswith("fato:") else None,
                ), "checagem")
            out.append({"falsificador": r["id"], "valor": valor, "cumpriu": cumpriu, "ref": ref, "detalhe": detalhe})
    return out
