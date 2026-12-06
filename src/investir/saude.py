"""Contrato de saúde operacional (sem HTML, rede, escrita ou dados pessoais).

`resumo()` devolve componentes com status, tentativa, sucesso, cadência e detalhe.
Datas de execução são ISO UTC; datas de referência são ISO (AAAA-MM-DD).
Não se infere sucesso de mtime, existência de banco ou ausência de trabalho.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import ExitStack, closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import execucoes, sec_contato
from .mercado import frescor
from .radar import base as rbase
from .radar.sec13f import LIMITACAO_EMENDAS
from .terminal import banco as tbanco, fila
from .web import dados

BAHIA = ZoneInfo("America/Bahia")
CADENCIA_RITUAL = "Diária, às 07h, e ao salvar Meus dados"
CADENCIA_MERCADO = "Por pregão (1 dia útil de tolerância)"
CADENCIA_PESQUISA = "Semanal, sábado às 07h30"
CADENCIA_TERMINAL = "A cada 5 minutos (rodada de até 20 min)"
CADENCIA_LEITOR_CARTAS = "Diária, às 13h30 (America/Bahia)"

ATENCAO = frozenset({"atrasado", "parcial", "falhou", "sem_dados", "base_ausente"})


def _home() -> Path:
    return Path(os.environ.get("INVESTIR_HOME", Path.home() / ".investir"))


def _instante(valor) -> datetime | None:
    """Aceita exclusivamente carimbos de tempo válidos e com fuso."""
    try:
        dt = datetime.fromisoformat(valor)
        return dt.astimezone(UTC) if dt.tzinfo is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def _ts(valor) -> str | None:
    dt = _instante(valor)
    return dt.isoformat() if dt else None


def _dia(valor) -> str | None:
    try:
        return date.fromisoformat(valor).isoformat()
    except (ValueError, TypeError):
        return None


def _registro(status: str, cadencia: str, detalhe: str, tentativa=None, sucesso=None, **extras) -> dict:
    return {"status": status, "ultima_tentativa": _ts(tentativa), "ultimo_sucesso": _ts(sucesso),
            "cadencia": cadencia, "detalhe": detalhe, **extras}


def _seguro(funcao, cadencia, *args):
    # Uma base com erro não deve impedir a leitura das demais nem publicar
    # mensagens SQLite, caminhos, conteúdo de registros ou exceções de fontes.
    try:
        return funcao(*args)
    except Exception:
        return _registro("falhou", cadencia, "Não foi possível consultar a situação.")


def _recente(valor, agora, limite: timedelta) -> bool:
    dt = _instante(valor)
    return dt is not None and timedelta(0) <= agora - dt <= limite


def _execucao(registro: dict, agora: datetime, cadencia: str, *,
              validade: timedelta, duracao_maxima: timedelta) -> dict:
    tentativa, sucesso = registro.get("inicio"), registro.get("ultimo_sucesso")
    status = registro.get("status")
    if status == "iniciada":
        if _recente(tentativa, agora, duracao_maxima):
            status, detalhe = "em_andamento", "Rodada iniciada; aguardando conclusão."
        else:
            status, detalhe = "falhou", "Rodada ficou sem conclusão no prazo esperado."
    elif status == "ok" and _recente(sucesso, agora, validade):
        detalhe = "Última rodada concluída com sucesso."
    elif status == "ok":
        status, detalhe = "atrasado", "Falta uma nova rodada válida no prazo esperado."
    elif status == "parcial":
        detalhe = "Última rodada terminou com lacunas ou falhas parciais."
    elif status == "falhou":
        detalhe = "Última rodada não foi concluída com sucesso."
    else:
        status, detalhe = "sem_dados", "Ainda não há uma rodada registrada."
    return _registro(status, cadencia, detalhe, tentativa, sucesso)


def _ritual(agora: datetime, hoje: date, memoria: dados.Resumo | None) -> dict:
    cadencia = CADENCIA_RITUAL
    # config.home() cria diretório; não fazê-lo num GET de instalação ausente.
    if not _home().exists():
        return _registro("sem_dados", cadencia, "Preencha Meus dados para iniciar o ritual.")
    if memoria is None:
        return _registro("falhou", cadencia, "Não foi possível consultar a situação.")
    if memoria.integridade.estado in ("adulterada", "ilegivel"):
        return _registro("falhou", cadencia, "A memória não pôde ser validada.")
    situacao = memoria.situacao_ritual
    sucesso = memoria.ultimo_ritual_valido
    registro = execucoes.leitura("ritual")
    inicio_dt = _instante(registro.get("inicio"))
    fim_dt = _instante(registro.get("fim"))
    proposta_dt = _instante(situacao.proposta_ts)
    inicio = inicio_dt.isoformat() if inicio_dt else None
    proposta = proposta_dt.isoformat() if proposta_dt else None
    cli_mais_recente = inicio_dt is not None and (proposta_dt is None or (fim_dt or inicio_dt) >= proposta_dt)
    tentativa = inicio if cli_mais_recente else proposta
    status, detalhe = {
        "sem_dados": ("sem_dados", "Preencha Meus dados para iniciar o ritual."),
        "incompleto": ("parcial", "Dados incompletos; a tentativa não vale como rodada válida."),
        "aguardando_ritual": ("atrasado", "Falta uma rodada válida para os dados salvos."),
        "macro_vencido": ("atrasado", "Dados do Banco Central vencidos; a rodada não é válida hoje."),
        "alerta": ("falhou", "A última proposta registrada não comprova uma rodada válida."),
        "proposta_vencida": ("atrasado", "A última proposta válida não é de hoje."),
        "atual": ("ok", "Proposta atual, com dados completos e macro válido."),
    }[situacao.status]
    if situacao.status == "aguardando_ritual" and memoria.integridade.estado == "ausente":
        status, detalhe = "base_ausente", "A memória do ritual ainda não existe."
    # A vigência da proposta em Hoje continua diária. Operacionalmente, antes
    # do próximo horário do timer, a rodada anterior ainda está no prazo.
    if situacao.status == "proposta_vencida":
        local = agora.astimezone(BAHIA)
        dia_devido = local.date() - timedelta(days=local.hour < 7)
        if situacao.proposta_data and dia_devido.isoformat() <= situacao.proposta_data <= hoje.isoformat():
            status, detalhe = "ok", "Rodada anterior válida; a próxima ainda não venceu. Hoje aguarda nova proposta."
    # Uma tentativa da CLI que não chegou à gravação da proposta (ou falhou
    # depois dela) não pode ser escondida pela última proposta válida.
    if cli_mais_recente:
        if registro["status"] in ("falhou", "alerta"):
            status, detalhe = "falhou", "A última execução do ritual não foi válida."
        elif registro["status"] == "macro_vencido":
            status, detalhe = "atrasado", "A última execução usou macro vencido ou inválido."
        elif registro["status"] == "incompleto" and status == "ok":
            status, detalhe = "parcial", "A última execução recebeu dados incompletos."
        elif registro["status"] == "iniciada" and (proposta_dt is None or inicio_dt >= proposta_dt):
            status, detalhe = (
                ("em_andamento", "Ritual em andamento; ainda sem conclusão.")
                if _recente(inicio, agora, timedelta(hours=1)) else
                ("falhou", "Ritual iniciado sem conclusão registrada.")
            )
    if status == "ok" and not _recente(sucesso, agora, timedelta(days=2)):
        status, detalhe = "atrasado", "Não há data de sucesso recente comprovada."
    return _registro(status, cadencia, detalhe, tentativa, sucesso,
                     data_proposta=_dia(situacao.proposta_data), data_macro=_dia(situacao.macro_da_proposta))


def _dia_da_execucao(valor) -> str | None:
    dt = _instante(valor)
    return dt.astimezone(BAHIA).date().isoformat() if dt else None


def _etapa_mercado(status: str, tentativa, sucesso, data_referencia, agora: datetime, hoje: date) -> tuple[str, str]:
    if status == "erro":
        return "falhou", "A última execução falhou."
    if status == "parcial":
        return "parcial", "Parte dos insumos ou resultados não foi validada."
    if status == "iniciada":
        if _recente(tentativa, agora, timedelta(minutes=45)):
            return "em_andamento", "Rodada iniciada; aguardando conclusão."
        return "falhou", "Rodada sem conclusão no prazo esperado."
    if status != "ok" or not sucesso or not data_referencia:
        return "sem_dados", "Ainda não há rodada válida comprovada."
    dt = _instante(sucesso)
    if not (dt and dt <= agora and frescor.data_fresca(data_referencia, hoje)
            and frescor.data_fresca(_dia_da_execucao(sucesso), hoje)):
        return "atrasado", "Último resultado fora da tolerância por pregão."
    return "ok", "Última rodada válida dentro do prazo por pregão."


def _mercado(agora: datetime) -> tuple[dict, dict]:
    cadencia = CADENCIA_MERCADO
    path = _home() / "mercado.sqlite"
    if not path.exists():
        ausente = _registro("base_ausente", cadencia, "A base de mercado ainda não existe.")
        return ausente, ausente.copy()
    hoje = frescor.dia_mercado(agora)
    m = frescor.saude_mercado(path, hoje)
    pregao, data_notas = _dia(m["ultimo_pregao"]), _dia(m["data_notas"])
    status, detalhe = _etapa_mercado(m["status"], m["ultima_tentativa"], m["ultimo_sucesso"], pregao, agora, hoje)
    mercado = _registro(status, cadencia, detalhe, m["ultima_tentativa"], m["ultimo_sucesso"], ultimo_pregao=pregao)
    p = m["fontes"].get("pontuacao", {})
    status, detalhe = _etapa_mercado(p.get("status", "erro" if m["status"] == "erro" else "sem-dados"),
                                   p.get("ultima_tentativa"), p.get("ultimo_sucesso"), data_notas, agora, hoje)
    if status == "ok" and not m["notas_frescas"]:
        status, detalhe = "parcial", "Há notas sem frescor comprovado."
    contagens = {k: int(m["notas"][k]) for k in ("frescas", "antigas", "sem_nota")}
    notas = _registro(status, cadencia, detalhe, p.get("ultima_tentativa"), p.get("ultimo_sucesso"),
                      data_notas=data_notas, contagens=contagens)
    return mercado, notas


# Identidades públicas fixas. Não publicar nomes de feeds, investidores ou
# canais configurados pelo dono (podem conter tickers, URLs ou segredos).
FONTES_RADAR = {
    "mercado": "Sinais de mercado", "feeds": "Cartas e feeds", "cda": "Carteiras CDA",
    "13f": "Carteiras 13F", "discussoes": "Discussões", "historico": "Histórico de gestoras",
    "trechos": "Trechos das cartas",
    "bluesky": "Bluesky", "x": "X", "google_noticias": "Notícias por papel",
}


def _radar(agora: datetime) -> dict:
    rad = rbase.saude_fontes(_home() / "radar" / "radar.sqlite", agora_em=agora)
    fontes, indices = {}, {}
    for f in rad["fontes"]:
        nome, grupo = f["fonte"], f["grupo"]
        cadencia = {"mercado": "Por pregão", "feeds": "Diária", "discussoes": "Diária",
                    "cda": "Mensal", "historico": "Mensal", "13f": "Trimestral", "trechos": "Diária"}[grupo]
        if nome in FONTES_RADAR:
            chave, rotulo = nome, FONTES_RADAR[nome]
        else:
            prefixo = nome.split(":", 1)[0]  # categorias conhecidas pelo contrato do Radar
            tipo = {
                "feed": "Feed",
                "13f": "Investidor 13F",
                "youtube": "Canal YouTube",
                "bluesky": "Autor Bluesky",
            }[prefixo]
            indices[prefixo] = indices.get(prefixo, 0) + 1
            chave, rotulo = f"{prefixo}:{indices[prefixo]}", f"{tipo} {indices[prefixo]}"
        st = f["status"]
        if rad["status"] == "base_ausente":
            status, detalhe = "base_ausente", "A base do Radar ainda não existe."
        elif rad["status"] == "erro":
            status, detalhe = "falhou", "Não foi possível ler a base do Radar."
        elif st == rbase.DESABILITADA:
            status, detalhe = "desabilitado", "Fonte não habilitada ou sem configuração."
            # Só mensagens fixas da política SEC; nunca repassa detalhe livre da coleta.
            if grupo == "13f" and f["detalhe"] in sec_contato.MOTIVOS.values():
                detalhe = f["detalhe"]
        elif st == rbase.SEM_COMPARAVEIS:
            status, detalhe = "sem_dados", "Menos de dois relatórios 13F comparáveis."
        elif st == rbase.ERRO:
            status, detalhe = "falhou", "A última consulta falhou."
        elif st == rbase.PARCIAL:
            status, detalhe = "parcial", "Algumas consultas falharam ou ficaram incompletas."
        elif st in rbase.SUCESSOS and f["ultimo_sucesso"]:
            if f["antigo"]:
                status, detalhe = "atrasado", "O último sucesso está fora do prazo da fonte."
            else:
                if f["ultima_tentativa"] != f["ultimo_sucesso"]:
                    status, detalhe = "ok", "Verificação sem novo sucesso; o último válido está no prazo."
                else:
                    status, detalhe = "ok", ("Consulta válida, sem novidades." if st == rbase.SEM_NOVIDADES
                                             else "Consulta válida, com novidades.")
        else:
            status, detalhe = "sem_dados", "Ainda não há sucesso de coleta comprovado."
        if grupo == "13f":
            detalhe = f"{detalhe} {LIMITACAO_EMENDAS}"
        fontes[chave] = _registro(status, cadencia, detalhe, f["ultima_tentativa"], f["ultimo_sucesso"],
                                   nome=rotulo, grupo=grupo, cadencia_dias=f["cadencia_dias"],
                                   limite_dias=f["limite_dias"])
    # Cada fonte tem sua própria janela. Uma data de sucesso global seria
    # ambígua: uma fonte diária não pode revalidar outra de frequência trimestral.
    ativos = [v["status"] for v in fontes.values() if v["status"] != "desabilitado"]
    if not ativos:
        status = "desabilitado"
    elif len(set(ativos)) == 1:
        status = ativos[0]
    elif set(ativos) <= {"falhou", "sem_dados"} and "falhou" in ativos:
        status = "falhou"
    else:
        status = "parcial"
    ultima = max((v["ultima_tentativa"] for v in fontes.values() if v["ultima_tentativa"]), default=None)
    contagens = {s: sum(v["status"] == s for v in fontes.values()) for s in sorted(set(v["status"] for v in fontes.values()))}
    return _registro(status, "Por fonte", "Consulte a tentativa e o sucesso de cada fonte.",
                     ultima, fontes=fontes, contagens=contagens)


def _pesquisa(agora: datetime) -> dict:
    cadencia = CADENCIA_PESQUISA
    r = _execucao(execucoes.leitura("pesquisa"), agora, cadencia,
                  validade=timedelta(days=7, hours=2), duracao_maxima=timedelta(minutes=90))
    path = _home() / "pesquisa" / "pesquisa.sqlite"
    if not path.exists():
        return r | {"status": "base_ausente", "detalhe": "A base de pesquisa ainda não existe."}
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as c:
            tem_fatos = c.execute("SELECT 1 FROM fatos LIMIT 1").fetchone() is not None
    except (sqlite3.Error, OSError):
        return r | {"status": "falhou", "detalhe": "Não foi possível consultar a base de pesquisa."}
    if r["status"] == "ok" and not tem_fatos:
        r.update(status="sem_dados", detalhe="A base não contém fatos da pesquisa.")
    return r


def _terminal(agora: datetime) -> dict:
    cadencia = CADENCIA_TERMINAL
    r = _execucao(execucoes.leitura("terminal"), agora, cadencia,
                  validade=timedelta(minutes=10), duracao_maxima=timedelta(minutes=22))
    try:
        with ExitStack() as pilha:
            c = tbanco.abrir_leitura(_home() / "terminal" / "terminal.sqlite")
            if c is not None:
                pilha.callback(c.close)
            cf = fila.abrir_leitura(_home() / "terminal-fila" / "fila.sqlite")
            if cf is not None:
                pilha.callback(cf.close)
            faltam = [nome for nome, base in (("terminal", c), ("fila", cf)) if base is None]
            if faltam:
                return r | {"status": "base_ausente", "detalhe": f"Base ausente: {' e '.join(faltam)}."}
            # Usa a mesma seleção de pedidos pendentes que o trabalhador; não conta
            # cancelados, concluídos, falhos nem aqueles que aguardam novos dados.
            estados = dict(c.execute(
                """SELECT estado, COUNT(*) FROM investigacoes_estados
                   WHERE id IN (SELECT MAX(id) FROM investigacoes_estados GROUP BY investigacao)
                   GROUP BY estado"""
            ))
            pendentes = fila.pendentes(cf, c)
            antigas = min((_ts(p["ts"]) for p in pendentes if _ts(p["ts"])), default=None)
            r["contagens"] = {"pendentes": len(pendentes), "falhas": estados.get("falhou", 0),
                              "aguardando_dados": estados.get("aguardando_dados", 0)}
            r["pedido_mais_antigo"] = antigas
            if r["status"] == "ok" and antigas and not _recente(antigas, agora, timedelta(minutes=25)):
                r.update(status="atrasado", detalhe="Há pedidos pendentes há mais de 25 minutos.")
            elif r["status"] == "ok":
                r["detalhe"] = "Trabalhador ativo; fila vazia." if not pendentes else "Trabalhador ativo; há pedidos na fila."
            return r
    except (sqlite3.Error, OSError, ValueError):
        return r | {"status": "falhou", "detalhe": "Não foi possível consultar o terminal ou a fila."}


def _col(colunas: set[str], *candidatas: str) -> str | None:
    for nome in candidatas:
        if nome in colunas:
            return nome
    return None


def _json_dict(valor) -> dict:
    if isinstance(valor, dict):
        return valor
    if not isinstance(valor, str) or not valor.strip():
        return {}
    try:
        dado = json.loads(valor)
        return dado if isinstance(dado, dict) else {}
    except (ValueError, TypeError):
        return {}


def _int_nao_neg(valor) -> int | None:
    if isinstance(valor, bool) or valor is None:
        return None
    try:
        n = int(valor)
        return n if n >= 0 else None
    except (ValueError, TypeError):
        return None


def _env_int(*nomes: str) -> int | None:
    for nome in nomes:
        bruto = os.environ.get(nome)
        if bruto is not None:
            n = _int_nao_neg(bruto.strip())
            if n is not None:
                return n
    return None


def _contar_tabela_exec(c: sqlite3.Connection, tabelas: set[str], candidatas: tuple[str, ...], exec_id) -> int | None:
    for tab in candidatas:
        if tab not in tabelas:
            continue
        cols = {r[1] for r in c.execute(f"PRAGMA table_info({tab})")}
        c_exec = _col(cols, "execucao_id", "rodada_id", "execucao", "rodada")
        if c_exec and exec_id is not None:
            return int(c.execute(f"SELECT COUNT(*) FROM {tab} WHERE {c_exec} = ?", (exec_id,)).fetchone()[0])
        return int(c.execute(f"SELECT COUNT(*) FROM {tab}").fetchone()[0])
    return None


def ler_leitor_cartas(agora: datetime | None = None, *, detalhado: bool = False) -> dict | None:
    """Lê `teses/leitor_cartas.sqlite` exclusivamente em `mode=ro`, sem criar arquivos.

    Quando `detalhado=False` (contrato de saúde), nunca lê nem retorna strings
    livres, tickers, gestoras, caminhos ou mensagens de exceção.
    """
    agora = (agora or datetime.now(UTC)).astimezone(UTC)
    path = _home() / "teses" / "leitor_cartas.sqlite"
    if not path.exists():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as c:
        c.row_factory = sqlite3.Row
        c.execute("BEGIN")
        tabelas = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        tab_exec = "execucoes" if "execucoes" in tabelas else "rodadas" if "rodadas" in tabelas else None
        if tab_exec is None:
            raise sqlite3.OperationalError("tabela de execuções ausente")
        cols = {r[1] for r in c.execute(f"PRAGMA table_info({tab_exec})")}
        c_id = _col(cols, "id") or "rowid"
        c_inicio = _col(cols, "inicio", "iniciada_em", "ts", "criada_em")
        c_fim = _col(cols, "fim", "finalizada_em", "concluida_em", "encerrada_em")
        c_status = _col(cols, "status", "estado")
        if c_inicio is None or c_status is None:
            raise sqlite3.OperationalError("colunas mínimas ausentes")
        c_imp = _col(cols, "teses_importadas", "importadas", "teses_criadas", "teses")
        c_desc = _col(cols, "descartes", "candidatos_descartados", "descartados", "rejeicoes")
        c_docs = _col(cols, "documentos_lidos", "docs_lidos", "documentos", "documentos_processados")
        c_cham = _col(cols, "chamadas_modelo", "chamadas", "chamadas_llm")
        c_teto_docs = _col(cols, "teto_documentos", "limite_documentos", "teto_docs")
        c_teto_cham = _col(cols, "teto_chamadas", "limite_chamadas")
        c_resumo = _col(cols, "resumo")
        c_det = _col(cols, "detalhe", "motivo", "erro") if detalhado else None
        c_prov = _col(cols, "provedor", "cli", "agente") if detalhado else None
        c_mod = _col(cols, "modelo") if detalhado else None

        ult = c.execute(f"SELECT {c_id} AS _id, * FROM {tab_exec} ORDER BY {c_id} DESC LIMIT 1").fetchone()
        if ult is None:
            base = {
                "vazio": True,
                "status_bruto": None,
                "inicio": None,
                "fim": None,
                "ultimo_sucesso": None,
                "contagens": {"teses_importadas": 0, "descartes": 0, "lacunas_recentes": 0},
            }
            if detalhado:
                base |= {
                    "uso_hoje": {
                        "documentos": 0,
                        "teto_documentos": _env_int("INVESTIR_LEITOR_CARTAS_TETO_DOCUMENTOS", "INVESTIR_LEITOR_CARTAS_TETO_DOCS", "INVESTIR_LEITOR_TETO_DOCS"),
                        "chamadas": 0,
                        "teto_chamadas": _env_int("INVESTIR_LEITOR_CARTAS_TETO_CHAMADAS", "INVESTIR_LEITOR_TETO_CHAMADAS"),
                    },
                    "lacunas": [],
                }
            return base

        ult_id = ult["_id"]
        resumo_ult = _json_dict(ult[c_resumo]) if c_resumo else {}
        status_bruto = str(ult[c_status] or "").strip().lower()
        inicio = _ts(ult[c_inicio])
        fim = _ts(ult[c_fim]) if c_fim else None

        # Último sucesso vem EXCLUSIVAMENTE de execuções com status 'ok'.
        sel_fim = c_fim if c_fim else "NULL"
        ok_rows = c.execute(
            f"SELECT {sel_fim} AS _fim, {c_inicio} AS _ini FROM {tab_exec} "
            f"WHERE LOWER({c_status}) = 'ok' ORDER BY {c_id} DESC LIMIT 50"
        ).fetchall()
        sucessos_dt = [dt for r in ok_rows if (dt := _instante(r["_fim"]) or _instante(r["_ini"])) is not None]
        ultimo_sucesso = max(sucessos_dt).isoformat() if sucessos_dt else None

        teses_imp = _int_nao_neg(ult[c_imp]) if c_imp else None
        if teses_imp is None:
            for k in ("teses_importadas", "importadas", "teses_criadas", "teses"):
                teses_imp = _int_nao_neg(resumo_ult.get(k))
                if teses_imp is not None:
                    break
        if teses_imp is None:
            teses_imp = _contar_tabela_exec(c, tabelas, ("teses_importadas", "importacoes"), ult_id)
        teses_imp = int(teses_imp or 0)

        descartes = _int_nao_neg(ult[c_desc]) if c_desc else None
        if descartes is None:
            for k in ("descartes", "candidatos_descartados", "descartados", "rejeicoes"):
                descartes = _int_nao_neg(resumo_ult.get(k))
                if descartes is not None:
                    break
        if descartes is None:
            descartes = _contar_tabela_exec(c, tabelas, ("descartes", "candidatos_descartados", "rejeicoes"), ult_id)
        descartes = int(descartes or 0)

        janela = timedelta(days=7)
        duracao_max = timedelta(minutes=35)
        execs_com_lacuna: set[int] = set()
        lacunas_total = 0
        lacunas_lista: list[dict] = []

        tab_lac = next((t for t in ("lacunas", "erros", "falhas") if t in tabelas), None)
        if tab_lac is not None:
            lcols = {r[1] for r in c.execute(f"PRAGMA table_info({tab_lac})")}
            c_lid = _col(lcols, "id") or "rowid"
            c_lex = _col(lcols, "execucao_id", "rodada_id", "execucao", "rodada")
            c_lts = _col(lcols, "ts", "criada_em", "registrada_em", "em", "data")
            c_ltipo = _col(lcols, "tipo", "motivo", "codigo", "categoria") if detalhado else None
            c_ldet = _col(lcols, "detalhe", "descricao", "mensagem", "erro") if detalhado else None
            for r in c.execute(f"SELECT * FROM {tab_lac} ORDER BY {c_lid} DESC LIMIT 50").fetchall():
                dt_l = _instante(r[c_lts]) if c_lts else None
                if dt_l is not None and agora - dt_l > janela:
                    continue
                lacunas_total += 1
                if c_lex and r[c_lex] is not None:
                    try:
                        execs_com_lacuna.add(int(r[c_lex]))
                    except (ValueError, TypeError):
                        pass
                if detalhado:
                    lacunas_lista.append({
                        "ts": dt_l.isoformat() if dt_l else None,
                        "tipo": str(r[c_ltipo] or "erro").strip().lower() if c_ltipo else "erro",
                        "detalhe": str(r[c_ldet] or "").strip()[:240] if c_ldet else "",
                    })

        recentes = c.execute(f"SELECT {c_id} AS _id, * FROM {tab_exec} ORDER BY {c_id} DESC LIMIT 30").fetchall()
        for r in recentes:
            rid = r["_id"]
            if rid in execs_com_lacuna:
                continue
            dt_ini = _instante(r[c_inicio])
            if dt_ini is not None and agora - dt_ini > janela:
                continue
            st = str(r[c_status] or "").strip().lower()
            expirada = st == "iniciada" and not _recente(r[c_inicio], agora, duracao_max)
            if st not in ("falhou", "erro", "sem_modelo", "teto", "parcial") and not expirada:
                continue
            res_r = _json_dict(r[c_resumo]) if c_resumo else {}
            lacs_json = res_r.get("lacunas") if isinstance(res_r.get("lacunas"), list) else None
            if lacs_json:
                lacunas_total += len(lacs_json)
                if detalhado:
                    ts_r = _ts(r[c_fim]) if c_fim else None
                    ts_r = ts_r or _ts(r[c_inicio])
                    for item in lacs_json[:5]:
                        if isinstance(item, dict):
                            lacunas_lista.append({
                                "ts": _ts(item.get("ts")) or ts_r,
                                "tipo": str(item.get("tipo") or item.get("motivo") or st).strip().lower(),
                                "detalhe": str(item.get("detalhe") or item.get("mensagem") or "").strip()[:240],
                            })
                        else:
                            lacunas_lista.append({"ts": ts_r, "tipo": st, "detalhe": str(item).strip()[:240]})
            else:
                lacunas_total += 1
                if detalhado:
                    ts_r = (_ts(r[c_fim]) if c_fim else None) or _ts(r[c_inicio])
                    lacunas_lista.append({
                        "ts": ts_r,
                        "tipo": "expirada" if expirada else st,
                        "detalhe": str(r[c_det] or "").strip()[:240] if c_det else "",
                    })

        resultado = {
            "vazio": False,
            "status_bruto": status_bruto,
            "inicio": inicio,
            "fim": fim,
            "ultimo_sucesso": ultimo_sucesso,
            "contagens": {
                "teses_importadas": teses_imp,
                "descartes": descartes,
                "lacunas_recentes": int(lacunas_total),
            },
        }
        if not detalhado:
            return resultado

        hoje_bahia = agora.astimezone(BAHIA).date()
        docs_hoje = 0
        chamadas_hoje = 0
        usou_col_docs = False
        usou_col_cham = False
        for r in c.execute(f"SELECT * FROM {tab_exec} ORDER BY {c_id} DESC LIMIT 100").fetchall():
            dt_ini = _instante(r[c_inicio])
            if dt_ini is None or dt_ini.astimezone(BAHIA).date() != hoje_bahia:
                continue
            res_r = _json_dict(r[c_resumo]) if c_resumo else {}
            d_val = _int_nao_neg(r[c_docs]) if c_docs else None
            if d_val is None:
                for k in ("documentos_lidos", "docs_lidos", "documentos", "documentos_processados"):
                    d_val = _int_nao_neg(res_r.get(k))
                    if d_val is not None:
                        break
            if d_val is not None:
                docs_hoje += d_val
                usou_col_docs = True
            ch_val = _int_nao_neg(r[c_cham]) if c_cham else None
            if ch_val is None:
                for k in ("chamadas_modelo", "chamadas", "chamadas_llm"):
                    ch_val = _int_nao_neg(res_r.get(k))
                    if ch_val is not None:
                        break
            if ch_val is not None:
                chamadas_hoje += ch_val
                usou_col_cham = True

        if not usou_col_docs or not usou_col_cham:
            tab_docs = next((t for t in ("documentos_lidos", "documentos", "leituras") if t in tabelas), None)
            if tab_docs is not None:
                dcols = {r[1] for r in c.execute(f"PRAGMA table_info({tab_docs})")}
                c_dts = _col(dcols, "ts", "lido_em", "processado_em", "criado_em")
                c_dch = _col(dcols, "chamadas", "chamadas_modelo")
                if c_dts:
                    for r in c.execute(f"SELECT * FROM {tab_docs} ORDER BY rowid DESC LIMIT 200").fetchall():
                        dt_d = _instante(r[c_dts])
                        if dt_d is None or dt_d.astimezone(BAHIA).date() != hoje_bahia:
                            continue
                        if not usou_col_docs:
                            docs_hoje += 1
                        if not usou_col_cham and c_dch:
                            chamadas_hoje += int(_int_nao_neg(r[c_dch]) or 0)

        teto_docs = _int_nao_neg(ult[c_teto_docs]) if c_teto_docs else None
        if teto_docs is None:
            for k in ("teto_documentos", "limite_documentos", "teto_docs"):
                teto_docs = _int_nao_neg(resumo_ult.get(k))
                if teto_docs is not None:
                    break
        if teto_docs is None:
            teto_docs = _env_int("INVESTIR_LEITOR_CARTAS_TETO_DOCUMENTOS", "INVESTIR_LEITOR_CARTAS_TETO_DOCS", "INVESTIR_LEITOR_TETO_DOCS")

        teto_cham = _int_nao_neg(ult[c_teto_cham]) if c_teto_cham else None
        if teto_cham is None:
            for k in ("teto_chamadas", "limite_chamadas"):
                teto_cham = _int_nao_neg(resumo_ult.get(k))
                if teto_cham is not None:
                    break
        if teto_cham is None:
            teto_cham = _env_int("INVESTIR_LEITOR_CARTAS_TETO_CHAMADAS", "INVESTIR_LEITOR_TETO_CHAMADAS")

        lacunas_lista.sort(key=lambda item: item.get("ts") or "", reverse=True)
        resultado |= {
            "provedor": str(ult[c_prov] or "").strip() if c_prov else "",
            "modelo": str(ult[c_mod] or "").strip() if c_mod else "",
            "uso_hoje": {
                "documentos": int(docs_hoje),
                "teto_documentos": teto_docs,
                "chamadas": int(chamadas_hoje),
                "teto_chamadas": teto_cham,
            },
            "lacunas": lacunas_lista[:5],
        }
        return resultado


def _leitor_cartas(agora: datetime) -> dict:
    cadencia = CADENCIA_LEITOR_CARTAS
    try:
        dados_leitor = ler_leitor_cartas(agora, detalhado=False)
    except (sqlite3.Error, OSError, ValueError):
        return _registro("falhou", cadencia, "Não foi possível consultar a base do leitor de cartas.")
    if dados_leitor is None:
        return _registro("base_ausente", cadencia, "A base do leitor de cartas ainda não existe.")
    if dados_leitor["vazio"]:
        return _registro("sem_dados", cadencia, "Ainda não há uma rodada registrada.",
                         contagens=dados_leitor["contagens"])
    tentativa = dados_leitor["inicio"]
    sucesso = dados_leitor["ultimo_sucesso"]
    st = dados_leitor["status_bruto"]
    if st == "iniciada":
        if _recente(tentativa, agora, timedelta(minutes=35)):
            status, detalhe = "em_andamento", "Rodada iniciada; aguardando conclusão."
        else:
            status, detalhe = "falhou", "Rodada ficou sem conclusão no prazo esperado."
    elif st == "ok" and _recente(sucesso, agora, timedelta(hours=26)):
        status, detalhe = "ok", "Última rodada concluída com sucesso."
    elif st == "ok":
        status, detalhe = "atrasado", "Falta uma nova rodada válida no prazo esperado."
    elif st == "parcial":
        status, detalhe = "parcial", "Última rodada terminou com lacunas ou falhas parciais."
    elif st == "teto":
        status, detalhe = "parcial", "Última rodada atingiu o teto diário configurado."
    elif st in ("falhou", "erro"):
        status, detalhe = "falhou", "Última rodada não foi concluída com sucesso."
    elif st == "sem_modelo":
        status, detalhe = "falhou", "Nenhum modelo autorizado disponível na última rodada."
    else:
        status, detalhe = "falhou", "Situação desconhecida na última rodada."
    return _registro(status, cadencia, detalhe, tentativa, sucesso, contagens=dados_leitor["contagens"])


def resumo(*, agora_em: datetime | None = None, memoria: dados.Resumo | None = None) -> dict:
    """Retrato das rotinas, com vocabulário comum e últimas datas comprovadas.

    `agora_em`, com fuso, permite avaliar uma fixture numa data de referência.
    A ausência de registro legado permanece sem confirmação, nunca vira sucesso.
    """
    agora = (agora_em or datetime.now(UTC)).astimezone(UTC)
    hoje = agora.astimezone(BAHIA).date() if agora_em else date.today()
    try:
        mercado, notas = _mercado(agora)
    except Exception:
        mercado, notas = (_registro("falhou", CADENCIA_MERCADO, "Não foi possível consultar a situação.")
                          for _ in range(2))
    if memoria is None and _home().exists():
        try:
            memoria = dados.resumo(hoje)
        except Exception:
            # Erros nos arquivos de entrada/política não ocultam o estado
            # da memória nem interrompem os demais componentes da M1.
            pass
    integ = memoria.integridade if memoria is not None else dados.integridade()
    componentes = {
        "ritual": _seguro(_ritual, CADENCIA_RITUAL, agora, hoje, memoria),
        "mercado": mercado,
        "notas": notas,
        "radar": _seguro(_radar, "Por fonte", agora),
        "pesquisa": _seguro(_pesquisa, CADENCIA_PESQUISA, agora),
        "terminal": _seguro(_terminal, CADENCIA_TERMINAL, agora),
        "leitor_cartas": _seguro(_leitor_cartas, CADENCIA_LEITOR_CARTAS, agora),
    }
    return {"consultado_em": agora.isoformat(), "componentes": componentes,
            "memoria": {"estado": integ.estado},
            "atencao": sum(v["status"] in ATENCAO for v in componentes.values())}


# Bases dos caminhos principais do painel. Registros de execução e tabelas
# de pontuação são opcionais em instalações legadas; frescor é outro contrato.
_BASES_PRONTIDAO = {
    "mercado.sqlite": ("ativos", "precos", "tecnico", "fundamentos", "coletas"),
    "radar/radar.sqlite": ("itens", "coletas", "acoes", "carteiras"),
    "pesquisa/pesquisa.sqlite": ("fatos", "artefatos", "emissores", "series"),
    "teses/teses.sqlite": ("teses", "versoes", "comentarios", "debates", "registros"),
    "terminal/terminal.sqlite": ("investigacoes", "investigacoes_estados", "nos"),
    "terminal-fila/fila.sqlite": ("pedidos", "cancelamentos"),
}


def pronto() -> bool:
    """Prontidão local (não frescor, nem sucesso das rotinas). Não cria bases."""
    try:
        if dados.integridade().estado not in ("vazia", "integra"):
            return False
        for nome, tabelas in _BASES_PRONTIDAO.items():
            path = _home() / nome
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as c:
                for tabela in tabelas:
                    c.execute(f"SELECT 1 FROM {tabela} LIMIT 1").fetchone()
        return True
    except Exception:
        # Falha fechada: resposta pública não distingue lock, corrupção,
        # permissão ou erro inesperado. O detalhe autenticado é separado.
        return False
