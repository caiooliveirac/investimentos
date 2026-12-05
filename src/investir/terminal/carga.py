"""Rodadas auditáveis de alimentação do terminal. Cada etapa é independente.

As tentativas e resultados são pequenos registros operacionais, não payloads
de provedores, credenciais nem dados da carteira. Uma interrupção deixa a
rodada em andamento e as etapas já concluídas consultáveis.
"""

import json
import re
import sqlite3
from pathlib import Path
from zipfile import BadZipFile

from .. import sec_contato
from ..mercado import base as mercado
from . import banco, falsificadores, sementes, universo

ETAPAS = ("BR", "US", "SIC", "sementes")
PASTA_SEMENTES = Path("exemplos/cadeias")


def _carregar_pais(c, cp, pais, ano_fca, ano_receita_eua):
    avisos = []
    if pais == "US":
        # Não chamar carga agendada "ok" com apenas cache SEC e configuração
        # ausente, mesmo que a leitura offline isolada seja permitida.
        sec_contato.contato()
    if cp is None:
        return {"status": "erro", "motivo": "Base de pesquisa indisponível; última base válida preservada."}
    if pais == "BR":
        caminho = mercado.caminho()
        linhas, fonte = universo.linhas_br(cp, ano_fca, mercado=caminho if caminho.is_file() else None)
    else:
        linhas, fonte = universo.linhas_eua(cp, ano_receita_eua, avisos=avisos)
    n = universo.carregar(c, pais, linhas, fonte)
    return {"status": "parcial" if avisos else "ok", "n": n, "fonte": fonte, "avisos": avisos}


def _sic(c, cp, limite, etapa_us):
    sec_contato.contato()
    if etapa_us and etapa_us["status"] == "erro":
        return {"status": "erro", "motivo": "Lote adiado: listagem EUA indisponível ou anômala nesta rodada."}
    if not universo.contagem(c).get("US", {}).get("n"):
        return {"status": "erro", "motivo": "Sem listagem EUA válida para enriquecer."}
    if cp is None:
        return {"status": "erro", "motivo": "Base de pesquisa indisponível."}
    r = universo.lote_sic(c, cp, limite)
    if r["falhas"]:
        status = "parcial" if r["preenchidos"] else "erro"
        motivo = "Uma ou mais respostas SIC indisponíveis ou inválidas; pendências mantidas."
    elif r["pendentes"]:
        status, motivo = "parcial", "Ainda há pendências SIC; próximas rodadas completam o lote."
    else:
        status, motivo = "ok", "Sem pendências SIC; não se reconsulta SIC válido."
    return r | {"status": status, "motivo": motivo}


def _sementes(c, cp, pasta):
    if cp is None:
        return {"status": "erro", "motivo": "Base de pesquisa indisponível para validar as gravações."}
    arquivos = sorted(pasta.glob("*.json"))
    if not arquivos:
        return {"status": "erro", "motivo": "Nenhum arquivo de semente encontrado."}
    resultados = []
    for arquivo in arquivos:
        try:
            r = sementes.importar_arquivo(c, cp, arquivo)
            status = "ok"
            if r["erros"]:
                status = "parcial" if (r["sustentadas"] or r["hipoteses"] or r["preservadas"]) else "erro"
            resultados.append({"arquivo": arquivo.name, "status": status,
                               "novas_sustentadas": r["sustentadas"], "novas_hipoteses": r["hipoteses"],
                               "preservadas": r["preservadas"], "erros": len(r["erros"])})
        except Exception:
            resultados.append({"arquivo": arquivo.name, "status": "erro", "motivo": "Falha ao importar semente offline."})
    universo.reindexar_fts(c)
    return {"status": _status(resultados), "arquivos": resultados,
            "origem": "sementes versionadas; importação offline, apenas novas relações"}


def _falsificadores(c, sujeito):
    checks = falsificadores.checar(c, sujeito=sujeito)
    sem_dado = sum(r["cumpriu"] is None for r in checks)
    return {"status": "parcial" if sem_dado else "ok", "checados": len(checks),
            "sem_dado": sem_dado, "cumpriram": sum(r["cumpriu"] is True for r in checks)}


def _status(resultados):
    estados = {r["status"] for r in resultados}
    if estados == {"ok"}:
        return "ok"
    if estados == {"bloqueada"}:
        return "bloqueada"
    if estados <= {"erro", "bloqueada"}:
        return "erro"
    return "parcial"


def _executar_etapa(fn):
    try:
        return fn()
    except sec_contato.ErroConfiguracaoSEC as exc:
        return {"status": "bloqueada", "motivo": str(exc), "configuracao": exc.motivo}
    except universo.ErroUniverso as exc:
        return {"status": "erro", "motivo": str(exc)}
    except RuntimeError as exc:
        # artefatos.obter fornece erro HTTP seguro; os outros textos não entram no log.
        http = re.search(r"Resposta HTTP ([1-5][0-9]{2})\.", str(exc))
        motivo = f"Fonte indisponível (HTTP {http[1]})." if http else "Fonte indisponível ou falha de comunicação."
        return {"status": "erro", "motivo": motivo + " Última base válida preservada."}
    except (BadZipFile, ValueError, TypeError, KeyError, AttributeError):
        return {"status": "erro", "motivo": "Formato da resposta inesperado ou inválido; última base válida preservada."}
    except (sqlite3.Error, OSError):
        return {"status": "erro", "motivo": "Falha de leitura ou escrita local; consulte a última base válida."}
    except Exception:
        # Não persistir exceções externas (podem incluir dados brutos ou contato).
        return {"status": "erro", "motivo": "Falha ao obter, validar ou gravar a etapa; consulte a última base válida."}


def executar(c, cp=None, *, etapas=ETAPAS, tipo="carga", ano_fca=None, ano_receita_eua=None,
            limite_sic=200, pasta=PASTA_SEMENTES, sujeito=None):
    inicio = banco.agora()
    with c:
        rodada = c.execute("INSERT INTO carga_rodadas(tipo,inicio,status) VALUES (?,?,'em_andamento')",
                           (tipo, inicio)).lastrowid
    resultados = {}
    for etapa in etapas:
        if etapa in ("BR", "US"):
            fn = lambda: _carregar_pais(c, cp, etapa, ano_fca, ano_receita_eua)
        elif etapa == "SIC":
            fn = lambda: _sic(c, cp, limite_sic, resultados.get("US"))
        elif etapa == "sementes":
            fn = lambda: _sementes(c, cp, pasta)
        elif etapa == "falsificadores":
            fn = lambda: _falsificadores(c, sujeito)
        else:
            raise ValueError("Etapa desconhecida.")
        r = _executar_etapa(fn)
        ts = banco.agora()
        if etapa in ("BR", "US", "SIC"):
            r["cobertura"] = universo.contagem(c).get("US" if etapa == "SIC" else etapa, {})
        with c:
            c.execute("INSERT INTO carga_etapas(rodada,etapa,ts,status,resultado) VALUES (?,?,?,?,?)",
                      (rodada, etapa, ts, r["status"], json.dumps(r, ensure_ascii=False)))
        resultados[etapa] = r | {"ts": ts}
    status = _status(resultados.values())
    fim = banco.agora()
    with c:
        c.execute("UPDATE carga_rodadas SET fim=?,status=? WHERE id=?", (fim, status, rodada))
    return {"id": rodada, "tipo": tipo, "inicio": inicio, "fim": fim, "status": status, "etapas": resultados}


def _etapa(r):
    return json.loads(r["resultado"]) | {"ts": r["ts"], "rodada": r["rodada"]} if r else None


def _ultima_rodada(c, tipo):
    r = c.execute("SELECT * FROM carga_rodadas WHERE tipo=? ORDER BY id DESC LIMIT 1", (tipo,)).fetchone()
    if r is None:
        return None
    return dict(r) | {"etapas": {e["etapa"]: _etapa(e)
                                for e in c.execute("SELECT * FROM carga_etapas WHERE rodada=?", (r["id"],))}}


def situacao(c):
    """Leitura para CLI e web: cobertura atual separada da última tentativa.

    Também abre bases legadas sem exigir migração em caminho somente leitura.
    """
    if c is None:
        return {}
    if c.in_transaction:
        return _situacao(c)
    c.execute("BEGIN")  # mesmo retrato SQLite entre contagens, cargas e etapas
    try:
        return _situacao(c)
    finally:
        c.rollback()  # leitura, inclusive no mode=ro


def _situacao(c):
    ts = banco.agora()
    tabelas = {r["name"] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "universo" not in tabelas:
        return {}
    contagens = universo.contagem(c)
    tem_rodadas = "carga_rodadas" in tabelas and "carga_etapas" in tabelas
    out = {"consultado_em": ts}
    for pais in ("BR", "US"):
        ultima_base = c.execute("SELECT ts,n,fonte FROM universo_cargas WHERE pais=? AND n>0 ORDER BY id DESC LIMIT 1",
                                (pais,)).fetchone() if "universo_cargas" in tabelas else None
        out[pais] = contagens.get(pais, dict(n=0, com_setor=0, com_sic=0, com_porte=0, ausentes=0,
                                             setor_incerto=0, porte_descritivo=0, sic_em=None)).copy()
        out[pais]["ultima_base_valida"] = dict(ultima_base) if ultima_base else None
        out[pais]["ultima_tentativa"] = _etapa(c.execute(
            "SELECT * FROM carga_etapas WHERE etapa=? ORDER BY rodada DESC LIMIT 1", (pais,)).fetchone()) if tem_rodadas else None
    out["ultima_rodada"] = _ultima_rodada(c, "carga") if tem_rodadas else None
    out["ultima_checagem"] = _ultima_rodada(c, "falsificadores") if tem_rodadas else None
    out["ultimo_lote_sic"] = _etapa(c.execute(
        "SELECT * FROM carga_etapas WHERE etapa='SIC' ORDER BY rodada DESC LIMIT 1").fetchone()) if tem_rodadas else None
    return out
