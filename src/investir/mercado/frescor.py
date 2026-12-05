"""Contrato único de frescor dos insumos e notas (coletor, análise, RV e painel).

O calendário observado vem de precos, não de técnico nem da data de execução.
Sem calendário de feriados, tolera-se um dia útil após o último pregão conhecido.
Fundamentus é um retrato datado da coleta, não a data do balanço; ETFs só usam técnico.
"""
from __future__ import annotations

import json
import math
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from ..analise.fundamentos import (
    NAO_COMPARAVEIS_FINANCEIRAS, eh_financeira, metricas_fundamentus_acao, metricas_fundamentus_fii,
)
from ..analise.ranking import LIQUIDEZ_MINIMA
from ..rv.politica import MAX_ATRASO_PREGOES
from . import base

FONTE_FUND = {"acao": "fundamentus-acoes", "fii": "fundamentus-fiis"}
MIN_PREGOES_LIQUIDEZ = 60
ILIQUIDO = "liquidez abaixo do mínimo do ranking"


def dia_mercado(agora: datetime | None = None) -> date:
    return (agora or datetime.now(ZoneInfo("America/Bahia"))).astimezone(ZoneInfo("America/Bahia")).date()


def dias_uteis_atraso(data: date, hoje: date) -> int:
    """Dias de segunda a sexta no intervalo (data, hoje]; fim de semana não envelhece."""
    dias = (hoje - data).days
    semanas, sobra = divmod(max(0, dias), 7)
    return semanas * 5 + sum((data + timedelta(days=i)).weekday() < 5 for i in range(1, sobra + 1))


def data_fresca(data: str | None, hoje: date) -> bool:
    if not data:
        return False
    try:
        d = date.fromisoformat(data)
    except ValueError:
        return False
    return d <= hoje and dias_uteis_atraso(d, hoje) <= MAX_ATRASO_PREGOES


def ultimo_pregao(c: sqlite3.Connection) -> str | None:
    return c.execute("SELECT MAX(data) FROM precos").fetchone()[0] if base.tem_tabela(c, "precos") else None


def _objeto(s: str | None) -> dict:
    try:
        d = json.loads(s or "{}")
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def carregar(c: sqlite3.Connection) -> dict[str, dict]:
    """Último registro de cada insumo por ticker, inclusive ativos sem nenhum dado."""
    c.row_factory = sqlite3.Row
    out = {r["ticker"]: {"ativo": dict(r), "fund": None, "tec": None, "preco_data": None}
           for r in c.execute("SELECT * FROM ativos")} if base.tem_tabela(c, "ativos") else {}
    if base.tem_tabela(c, "fundamentos"):
        for r in c.execute(
            """SELECT f.ticker, f.data, f.payload FROM fundamentos f
               JOIN (SELECT ticker, MAX(data) d FROM fundamentos WHERE fonte='fundamentus' GROUP BY ticker) u
                 ON u.ticker=f.ticker AND u.d=f.data AND f.fonte='fundamentus'"""
        ):
            if r["ticker"] in out:
                out[r["ticker"]]["fund"] = {**_objeto(r["payload"]), "data": r["data"]}
    if base.tem_tabela(c, "tecnico"):
        for r in c.execute(
            """SELECT t.* FROM tecnico t JOIN (SELECT ticker, MAX(data) d FROM tecnico GROUP BY ticker) u
               ON u.ticker=t.ticker AND u.d=t.data"""
        ):
            if r["ticker"] in out:
                out[r["ticker"]]["tec"] = dict(r)
    if out and base.tem_tabela(c, "precos"):
        for r in c.execute(
            "SELECT a.ticker, (SELECT MAX(p.data) FROM precos p WHERE p.ticker=a.ticker) d FROM ativos a"
        ):
            out[r["ticker"]]["preco_data"] = r["d"]
    return out


def _finito(v) -> bool:
    return isinstance(v, (int, float)) and math.isfinite(v)


def _tem_fundamentos(item: dict) -> bool:
    f, a = item["fund"], item["ativo"]
    if a["classe"] == "acao":
        m, _, _ = metricas_fundamentus_acao(f)
        m.pop("dy_12m")  # exibido, mas não faz parte da nota de ação
        if eh_financeira(a.get("setor")):
            for k in NAO_COMPARAVEIS_FINANCEIRAS:
                m[k] = None
    else:
        m = metricas_fundamentus_fii(f)
        if (m["p_vp"] or 0) <= 0:
            m["p_vp"] = None
    return any(_finito(v) for v in m.values())


def ultimas_notas(c: sqlite3.Connection) -> dict[str, dict]:
    """Última nota não nula de cada ticker, preferindo a série com proveniência."""
    out = {}
    if base.tem_tabela(c, "pontuacao"):
        # Só lê o JSON das últimas notas por ticker, sem carregar todo o histórico.
        rows = c.execute(
            """SELECT p.* FROM pontuacao p JOIN
               (SELECT ticker, MAX(data) d FROM pontuacao WHERE total IS NOT NULL GROUP BY ticker) u
                 ON u.ticker=p.ticker AND u.d=p.data
               WHERE p.total IS NOT NULL ORDER BY p.metodologia_versao DESC"""
        )
        for r in rows:
            d = dict(r)
            d["justificativa"] = _objeto(d["justificativa"])
            t = d["ticker"]
            out.setdefault(t, d)
        # Legado podia carimbar uma nota com data artificial (p.ex. sábado). Se há
        # nota posterior à data válida e sem proveniência, preferir a última comprovada.
        faltam = {t for t, n in out.items() if not n["justificativa"].get("coletas")}
        if faltam:
            # O esquema histórico tem PK (data,ticker,metodologia_versao),
            # não um índice por ticker. Fazer um SELECT por ativo varria o
            # histórico repetidamente. Agrupa de uma vez as últimas datas
            # comprováveis; desempata pela mesma metodologia que antes.
            comprovadas = c.execute(
                """SELECT p.* FROM pontuacao p JOIN
                   (SELECT ticker, MAX(data) d FROM pontuacao WHERE total IS NOT NULL
                    AND CASE WHEN json_valid(justificativa)
                             THEN json_type(justificativa, '$.coletas') END='object'
                    GROUP BY ticker) u ON u.ticker=p.ticker AND u.d=p.data
                   WHERE p.total IS NOT NULL
                   AND CASE WHEN json_valid(p.justificativa)
                            THEN json_type(p.justificativa, '$.coletas') END='object'
                   ORDER BY p.metodologia_versao DESC"""
            )
            for r in comprovadas:
                t = r["ticker"]
                if t in faltam:
                    out[t] = dict(r)
                    out[t]["justificativa"] = _objeto(r["justificativa"])
                    faltam.remove(t)

    return out


class Leitura:
    """Retrato dos insumos e resultados da última rodada. Não grava nada."""

    def __init__(self, c: sqlite3.Connection, hoje: date | None = None):
        self.hoje = hoje or dia_mercado()
        self.pregao = ultimo_pregao(c)
        self.itens = carregar(c)
        self.coletas = base.ultimas_coletas(c)
        self.detalhes = {f: _objeto(r["detalhe"]) for f, r in self.coletas.items()}
        self.tickers_validos = {
            f: set(self.detalhes.get(f, {}).get("tickers", [])) for f in ("tecnico", *FONTE_FUND.values())
        }
        self.rodada = self.coletas.get("mercado", {})
        self.tentativa = self.detalhes.get("mercado", {}).get("tentativa")
        if self.rodada.get("status") not in ("ok", "parcial"):
            self.tentativa = None

    def _fonte_valida(self, fonte: str, status=("ok",)) -> bool:
        r = self.coletas.get(fonte, {})
        return bool(self.tentativa and self.tentativa < r.get("id", 0) < self.rodada["id"]
                    and self.detalhes.get(fonte, {}).get("tentativa") == self.tentativa and r.get("status") in status)

    def fontes(self, classe: str) -> dict[str, int]:
        fontes = ["cotahist", "tecnico"]
        if classe in FONTE_FUND:
            fontes.append(FONTE_FUND[classe])
        return {f: self.coletas[f]["id"] for f in fontes}

    def motivo(self, ticker: str) -> str | None:
        """None somente se os insumos necessários à nota estão completos, atuais e validados."""
        item = self.itens[ticker]
        classe = item["ativo"]["classe"]
        if classe not in LIQUIDEZ_MINIMA:
            return "classe fora da metodologia"
        tec = item["tec"] or {}
        if not item["preco_data"]:
            return "sem cotações"
        if not tec:
            return "sem indicadores técnicos"
        if not data_fresca(self.pregao, self.hoje):
            return f"cotações vencidas (último pregão: {self.pregao})"
        if item["preco_data"] != self.pregao or tec.get("data") != self.pregao:
            return f"cotações/técnico não alcançam o último pregão ({self.pregao})"
        for fonte, status in (("cotahist", ("ok", "vazio")), ("tecnico", ("ok",))):
            if not self._fonte_valida(fonte, status):
                return f"{fonte}: sem coleta válida na última rodada"
            if self.detalhes[fonte].get("ultimo_pregao") != self.pregao:
                return f"{fonte}: pregão não validado pela coleta"
        if ticker not in self.tickers_validos["tecnico"]:
            return "indicadores técnicos não recalculados na última rodada"
        if (tec.get("pregoes") or 0) < MIN_PREGOES_LIQUIDEZ:
            return f"histórico insuficiente (menos de {MIN_PREGOES_LIQUIDEZ} pregões)"
        if not _finito(tec.get("fechamento")) or tec["fechamento"] <= 0:
            return "fechamento inválido"
        liq = tec.get("volume_fin_med_60d")
        if not _finito(liq):
            return "sem dados de liquidez"
        if liq < LIQUIDEZ_MINIMA[classe]:
            return ILIQUIDO
        if not any(_finito(tec.get(k)) for k in ("momentum_12_1", "vol_60d", "drawdown_52s", "mm200")):
            return "sem histórico suficiente para o técnico"
        if classe in FONTE_FUND:
            fund = item["fund"]
            fonte = FONTE_FUND[classe]
            if not fund:
                return "sem fundamentos coletados"
            if not self._fonte_valida(fonte):
                return f"{fonte}: sem coleta válida na última rodada"
            det = self.detalhes[fonte]
            if not data_fresca(fund.get("data"), self.hoje):
                return f"fundamentos vencidos ({fund.get('data')})"
            if fund["data"] != det.get("data") or ticker not in self.tickers_validos[fonte]:
                return "fundamentos ausentes no último retrato coletado"
            try:
                suficientes = _tem_fundamentos(item)
            except (ValueError, TypeError, OverflowError):
                suficientes = False
            if not suficientes:
                return "sem fundamentos suficientes para a nota"
        return None

    def notas(self, c: sqlite3.Connection) -> dict[str, dict]:
        """Última nota por ticker (mesmo vencida); sem nota é explícito e nunca vale zero."""
        out = ultimas_notas(c)
        for t, item in self.itens.items():
            if item["ativo"]["classe"] not in LIQUIDEZ_MINIMA and t not in out:
                continue
            motivo = self.motivo(t)
            n = out.setdefault(t, {"ticker": t, "total": None, "data": None, "justificativa": {}})
            if n["total"] is None:
                motivo = motivo or "pontuação ainda não calculada"
            elif not motivo:
                j = n["justificativa"]
                fonte_data = j.get("fonte_data") or {}
                if n["data"] != self.pregao or fonte_data.get("tecnico") != self.pregao:
                    motivo = f"nota não corresponde ao último pregão ({self.pregao})"
                elif j.get("coletas") != self.fontes(item["ativo"]["classe"]):
                    motivo = "nota não validada pelos insumos da última rodada"
                elif item["ativo"]["classe"] in FONTE_FUND and fonte_data.get("fundamentos") != item["fund"]["data"]:
                    motivo = "nota não usa o último retrato de fundamentos"
            n.update(fresca=motivo is None, motivo=motivo, alertas=n["justificativa"].get("alertas", []))
        # Um ativo removido do cadastro também não pode habilitar uma tese.
        for t in out.keys() - self.itens.keys():
            out[t].update(fresca=False, motivo="ativo sem cadastro atual", alertas=[])
        return out


def saude_mercado(caminho: Path | None = None, hoje: date | None = None) -> dict:
    """Contrato de leitura para saúde operacional, sem HTML, rede ou criação de banco.

    Datas de tentativa/sucesso são UTC (ISO). Sucesso = rodada completa de coleta,
    não apenas uma resposta HTTP. Frescor é avaliado novamente na leitura.
    """
    out = {"status": "sem-dados", "ultima_tentativa": None, "ultimo_sucesso": None,
           "ultimo_pregao": None, "data_notas": None, "datas_notas": [], "notas_frescas": False,
           "notas": {"frescas": 0, "antigas": 0, "sem_nota": 0}, "fontes": {}}
    try:
        c = base.abrir_leitura(caminho)
    except sqlite3.Error:
        return out | {"status": "erro"}
    if c is None:
        return out
    try:
        c.execute("BEGIN")
        leitura = Leitura(c, hoje)
        notas = leitura.notas(c)
        if base.tem_tabela(c, "coletas"):
            tentativa_mercado = c.execute(
                "SELECT MAX(ts) FROM coletas WHERE fonte='mercado' AND status='iniciada'").fetchone()[0]
            out["ultima_tentativa"] = tentativa_mercado or leitura.rodada.get("ts")
            out["ultimo_sucesso"] = c.execute(
                "SELECT MAX(ts) FROM coletas WHERE fonte='mercado' AND status='ok'").fetchone()[0]
            for f, r in leitura.coletas.items():
                tentativa = c.execute(
                    "SELECT MAX(ts) FROM coletas WHERE fonte=? AND status='iniciada'", (f,)).fetchone()[0]
                sucesso = c.execute(
                    "SELECT MAX(ts) FROM coletas WHERE fonte=? AND (status='ok' OR (fonte='cotahist' AND status='vazio'))",
                    (f,)
                ).fetchone()[0]
                out["fontes"][f] = {"status": r["status"], "ultima_tentativa": tentativa or r["ts"],
                                    "ultimo_sucesso": sucesso}
        cont = out["notas"]
        cont["frescas"] = sum(n["fresca"] for n in notas.values())
        cont["antigas"] = sum(not n["fresca"] and n["total"] is not None for n in notas.values())
        cont["sem_nota"] = sum(n["total"] is None for n in notas.values())
        # Exclusão normal por liquidez continua marcando a nota histórica como antiga (bloqueia RV),
        # mas não transforma uma rodada íntegra em falha/parcial permanente da saúde operacional.
        antigas_com_lacuna = sum(
            not n["fresca"] and n["total"] is not None and n.get("motivo") != ILIQUIDO
            for n in notas.values()
        )
        datas = sorted({n["data"] for n in notas.values() if n["data"]})
        out.update(status=leitura.rodada.get("status", "sem-dados"), ultimo_pregao=leitura.pregao,
                   data_notas=datas[-1] if datas else None, datas_notas=datas,
                   notas_frescas=cont["frescas"] > 0 and antigas_com_lacuna == 0)
        return out
    except sqlite3.Error:
        return out | {"status": "erro"}
    finally:
        c.close()
