"""Contrato de saúde operacional (sem HTML, rede, escrita ou dados pessoais).

`resumo()` devolve componentes com status, tentativa, sucesso, cadência e detalhe.
Datas de execução são ISO UTC; datas de referência são ISO (AAAA-MM-DD).
Não se infere sucesso de mtime, existência de banco ou ausência de trabalho.
"""

from __future__ import annotations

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
