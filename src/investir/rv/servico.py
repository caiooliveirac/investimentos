"""Junta memória (eventos) e mercado.sqlite para aplicar a política de renda variável.

Leitura do mercado.sqlite (contrato com o painel):
  ativos(ticker, classe, setor, subsetor)  -- FIIs: setor = Papel/Tijolo/Fundo de fundos/Híbrido, subsetor só p/ Tijolo
  tecnico(ticker, data, fechamento)
  pontuacao(data, ticker, metodologia_versao, total, justificativa JSON com "alertas")
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from ..mercado import frescor
from ..models import CandidatoSatelite, SateliteState
from ..store import Store
from .politica import EstadoTese, Gatilho, PoliticaRV, Posicao, carteira, estado_tese, gatilhos


class Mercado:
    """Acesso somente leitura ao mercado.sqlite; tolera arquivo ou tabelas ausentes."""

    def __init__(self, caminho: Path | None):
        self.conn = None
        if caminho and Path(caminho).exists():
            self.conn = sqlite3.connect(Path(caminho).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
            self.conn.row_factory = sqlite3.Row

    def close(self) -> None:
        if self.conn is not None:
            self.conn.close()

    def _q(self, sql: str, args=()) -> list[sqlite3.Row]:
        if not self.conn:
            return []
        try:
            return self.conn.execute(sql, args).fetchall()
        except sqlite3.OperationalError:
            return []

    def ativos(self) -> dict[str, dict]:
        return {r["ticker"]: dict(r) for r in self._q("SELECT * FROM ativos")}

    def precos(self) -> dict[str, float]:
        rows = self._q(
            """SELECT t.ticker, t.fechamento FROM tecnico t JOIN
               (SELECT ticker, MAX(data) d FROM tecnico GROUP BY ticker) u ON u.ticker=t.ticker AND u.d=t.data"""
        )
        return {r["ticker"]: r["fechamento"] for r in rows}

    def pontuacao_atual(self, hoje: date | None = None) -> dict[str, dict]:
        if not self.conn:
            return {}
        # A nota e os insumos são avaliados no mesmo snapshot SQLite, somente leitura.
        try:
            with self.conn:
                self.conn.execute("BEGIN")
                notas = frescor.Leitura(self.conn, hoje).notas(self.conn)
        except sqlite3.Error:
            return {}  # leitura indisponível: nenhuma tese ganha pontuação
        return {t: {k: n[k] for k in ("total", "data", "alertas", "fresca", "motivo")} for t, n in notas.items()}

    def historico_notas(self, ticker: str | None = None) -> dict[str, list[tuple[str, float | None]]]:
        sql, args = "SELECT ticker, data, total FROM pontuacao", ()
        if ticker:
            sql, args = sql + " WHERE ticker = ?", (ticker,)
        out: dict[str, list] = defaultdict(list)
        for r in self._q(sql + " ORDER BY data", args):
            out[r["ticker"]].append((r["data"], r["total"]))
        return out


def grupo_de(ativo: dict | None) -> str | None:
    if not ativo:
        return None
    if ativo.get("classe") == "fii":
        if (ativo.get("setor") or "").lower() == "tijolo" and ativo.get("subsetor"):
            return f"FII {ativo['subsetor']}"
        return f"FII {ativo.get('setor')}" if ativo.get("setor") else None
    return ativo.get("setor")


def substituidas(teses: dict[int, dict]) -> dict[int, int]:
    """tese antiga -> tese nova que a substitui (nova versão registrada pela oficina de teses)."""
    return {t["payload"]["substitui"]: tid for tid, t in teses.items() if t["payload"].get("substitui") in teses}


class RendaVariavel:
    def __init__(self, store: Store, mercado: Mercado, pol: PoliticaRV, tickers_nucleo: set[str] = frozenset()):
        self.store, self.mercado, self.pol = store, mercado, pol
        self.tickers_nucleo = set(tickers_nucleo)
        self._ativos = mercado.ativos()

    # -------------------------------------------------- memória
    def teses(self) -> tuple[dict[int, dict], dict[int, list[dict]]]:
        evs = self.store.todos("tese", "contestacao", "revisao", "resultado", "operacao", "gatilho")
        teses = {e["id"]: e for e in evs if e["type"] == "tese"}
        rel: dict[int, list[dict]] = defaultdict(list)
        for e in evs:
            if e["type"] != "tese" and e.get("ref") in teses:
                rel[e["ref"]].append(e)
        return teses, rel

    def posicoes(self) -> dict[str, Posicao]:
        pos = carteira(self.store.todos("operacao"))
        precos = self.mercado.precos()
        for t, p in pos.items():
            a = self._ativos.get(t)
            p.classe = (a or {}).get("classe") or "acao"
            p.grupo = grupo_de(a)
            p.preco_atual = precos.get(t)
        return pos

    # -------------------------------------------------- visões
    def estados(self, agora: datetime | None = None) -> dict[int, EstadoTese]:
        agora = agora or datetime.now(UTC)
        return self._estados(agora, self.mercado.pontuacao_atual(frescor.dia_mercado(agora)))

    def _estados(self, agora: datetime, pont: dict[str, dict]) -> dict[int, EstadoTese]:
        teses, rel = self.teses()
        est = {tid: estado_tese(t, rel.get(tid, []), agora, pont, self.pol) for tid, t in teses.items()}
        for velha, nova in substituidas(teses).items():
            est[velha] = EstadoTese(velha, "encerrada", [f"substituída pela tese #{nova}"], est[velha].tickers)
        return est

    def satelite(self, investido_nucleo: float, agora: datetime | None = None) -> SateliteState:
        pos = {t: p for t, p in self.posicoes().items() if t not in self.tickers_nucleo}
        valor_grupo: dict[str, float] = defaultdict(float)
        for p in pos.values():
            if p.grupo:
                valor_grupo[p.grupo] += p.valor
        agora = agora or datetime.now(UTC)
        pont = self.mercado.pontuacao_atual(frescor.dia_mercado(agora))
        cands = []
        for est in self._estados(agora, pont).values():
            if est.estado != "apta":
                continue
            for t in est.tickers:
                a = self._ativos.get(t) or {}
                cands.append(
                    CandidatoSatelite(
                        ticker=t, tese_id=est.tese_id, nota=pont[t]["total"], classe=a.get("classe") or "acao",
                        grupo=grupo_de(a), valor_atual=pos[t].valor if t in pos else 0.0,
                    )
                )
        return SateliteState(
            valor_satelite=sum(p.valor for p in pos.values()), valor_grupo=dict(valor_grupo), candidatos=cands
        )

    def verificar(self, investido_nucleo: float, agora: datetime | None = None) -> list[Gatilho]:
        agora = agora or datetime.now(UTC)
        pos = self.posicoes()
        teses, rel = self.teses()
        subst = substituidas(teses)
        abertas = {tid: t for tid, t in teses.items() if t["payload"].get("tickers") and tid not in subst}
        investido = investido_nucleo + sum(p.valor for t, p in pos.items() if t not in self.tickers_nucleo)
        hist = {t: [n for _, n in v] for t, v in self.mercado.historico_notas().items()}
        return gatilhos(pos, investido, abertas, rel, hist, agora, self.pol, self.tickers_nucleo)

    def registrar_gatilhos_novos(self, gs: list[Gatilho], janela_dias: int = 30) -> list[int]:
        """Grava só gatilhos cuja chave não foi registrada na janela (evita repetir todo dia)."""
        limite = datetime.now(UTC) - timedelta(days=janela_dias)
        recentes = {
            e["payload"].get("chave") for e in self.store.todos("gatilho") if datetime.fromisoformat(e["ts"]) >= limite
        }
        ids = []
        for g in gs:
            if g.chave in recentes:
                continue
            payload = {"chave": g.chave, "tipo": g.tipo, "ticker": g.ticker, "detalhe": g.detalhe, "valor": g.valor,
                       "politica": self.pol.versao}
            ids.append(self.store.append("gatilho", payload, author="politica-rv", ref=g.tese_id))
        return ids

    def acompanhamento(self, ticker: str) -> dict:
        ticker = ticker.upper()
        teses, rel = self.teses()
        ligadas = {tid: t for tid, t in teses.items() if ticker in (t["payload"].get("tickers") or [])}
        linha = []
        for tid, t in ligadas.items():
            linha.append(t)
            linha.extend(rel.get(tid, []))
        linha.extend(
            e for e in self.store.todos("operacao", "gatilho")
            if (e["payload"].get("ticker") == ticker) and e not in linha
        )
        linha.sort(key=lambda e: e["id"])
        pos = self.posicoes().get(ticker)
        estados = self.estados()
        return {
            "ticker": ticker,
            "ativo": self._ativos.get(ticker),
            "posicao": None if not pos else {
                "quantidade": pos.quantidade, "preco_medio": pos.preco_medio, "preco_atual": pos.preco_atual,
                "valor": pos.valor, "teses": sorted(pos.tese_ids),
            },
            "estado_teses": {tid: estados[tid].__dict__ for tid in ligadas},
            "historico_notas": self.mercado.historico_notas(ticker).get(ticker, []),
            "linha_do_tempo": linha,
        }
