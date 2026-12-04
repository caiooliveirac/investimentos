"""Perguntas abertas e seus fechamentos auditáveis."""

from ..teses.modelo import hash_conteudo
from .banco import agora, gravar
from .evidencia import obter


def registrar(c, lacuna, autor):
    d = lacuna.model_dump()
    id_ = "l" + hash_conteudo({"sujeito": lacuna.sujeito, "pergunta": lacuna.pergunta})[:15]
    with gravar(c):
        c.execute(
            """INSERT OR IGNORE INTO lacunas VALUES (
                :id,:sujeito,:pergunta,:por_que_importa,:fonte_candidata,:ts,:autor)""",
            d | {"id": id_, "autor": autor, "ts": agora()},
        )
    return id_


def fechar(c, id_, como, evidencia=None, nota=""):
    with gravar(c):
        if como == "respondida":
            ev = obter(c, evidencia) if evidencia else None
            if ev is None or not (ev.trecho_conferido or ev.fato_id):
                raise ValueError("fechamento exige evidência conferida")
        elif como != "descartada" or not nota.strip():
            raise ValueError("descarte exige justificativa")
        c.execute("INSERT INTO lacunas_fechamentos(lacuna,ts,como,evidencia,nota) VALUES (?,?,?,?,?)",
                  (id_, agora(), como, evidencia, nota))


def abertas(c, sujeito=None, limite=None, *, em=None):
    em = em.isoformat() if em is not None else None
    sql = """
        SELECT l.* FROM lacunas l
        WHERE (? IS NULL OR l.sujeito=?)
        AND NOT EXISTS (
            SELECT 1 FROM lacunas_fechamentos f LEFT JOIN evidencias e ON e.id=f.evidencia
            WHERE f.lacuna=l.id AND (? IS NULL OR e.publicado_em<=? OR
                (f.evidencia IS NULL AND substr(f.ts,1,10)<=?))
        )
        ORDER BY l.id LIMIT ?
    """
    return [dict(r) for r in c.execute(sql, (sujeito, sujeito, em, em, em, -1 if limite is None else limite))]
