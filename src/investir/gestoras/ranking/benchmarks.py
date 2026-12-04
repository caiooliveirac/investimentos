"""Séries de benchmarks total return alinhados por data (ADR 004 §4.3).

Fontes:
  - CDI: BCB SGS 12 (diário, % a.d.) composto em índice acumulado -> qualidade='oficial'
  - SELIC_META: BCB SGS 432 (% a.a.), para regimes de juro alto -> qualidade='oficial'
  - IBOV, SMLL, IDIV:
      1) CSV manual `$INVESTIR_HOME/gestoras/benchmarks/<CODIGO>.csv` (data;nivel) -> qualidade='oficial_manual'
      2) ETF do COTAHIST (BOVA11, SMAL11, DIVO11) via `investir.mercado.cotahist` -> qualidade='proxy_etf'
"""

from __future__ import annotations

import csv
import json
import logging
import sqlite3
import time
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path

import httpx

from ...mercado import cotahist
from .banco import benchmarks_dir, cache_dir

log = logging.getLogger("investir.gestoras.ranking.benchmarks")

SGS_INTERVALO_URL = (
    "https://api.bcb.gov.br/dados/serie/bcdata.sgs.{code}/dados"
    "?formato=json&dataInicial={ini}&dataFinal={fim}"
)

ETF_POR_BENCHMARK: dict[str, str] = {
    "IBOV": "BOVA11",
    "SMLL": "SMAL11",
    "IDIV": "DIVO11",
}

# Retornos oficiais de 2025 conferidos na t1 (publicação oficial B3) para medição do desvio do proxy ETF.
OFICIAL_2025: dict[str, float] = {
    "IBOV": 0.3395,
    "SMLL": 0.3070,
    "IDIV": 0.2999,
}

BENCHMARKS_BOLSA = ("IBOV", "SMLL", "IDIV")


def _parse_data_flex(s: str) -> date:
    s = (s or "").strip()
    if "/" in s:
        return datetime.strptime(s, "%d/%m/%Y").date()
    return date.fromisoformat(s)


def _parse_float(s: str) -> float:
    return float((s or "").strip().replace(",", "."))


def _blocos_datas(inicio: date, fim: date, bloco_anos: int = 2) -> list[tuple[date, date]]:
    blocos: list[tuple[date, date]] = []
    cur = inicio
    while cur <= fim:
        ano_fim = min(cur.year + bloco_anos - 1, fim.year)
        d_fim = min(date(ano_fim, 12, 31), fim)
        blocos.append((cur, d_fim))
        cur = date(ano_fim + 1, 1, 1)
    return blocos


def baixar_bcb_sgs(
    cli: httpx.Client,
    codigo_sgs: int,
    inicio: date,
    fim: date,
    *,
    bloco_anos: int = 2,
    usar_cache: bool = True,
) -> list[tuple[date, float]]:
    """Baixa série diária do BCB SGS em blocos datados (limite da API é 10 anos por requisição)."""
    pasta = cache_dir() / "bcb"
    pasta.mkdir(parents=True, exist_ok=True)
    hoje = date.today()
    por_dia: dict[date, float] = {}

    for d_ini, d_fim in _blocos_datas(inicio, fim, bloco_anos=bloco_anos):
        arq = pasta / f"sgs_{codigo_sgs}_{d_ini.isoformat()}_{d_fim.isoformat()}.json"
        dados: list[dict] | None = None
        if usar_cache and arq.exists() and d_fim < hoje:
            try:
                dados = json.loads(arq.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                dados = None

        if dados is None:
            url = SGS_INTERVALO_URL.format(
                code=codigo_sgs,
                ini=d_ini.strftime("%d/%m/%Y"),
                fim=d_fim.strftime("%d/%m/%Y"),
            )
            ultimo_erro: Exception | None = None
            for tentativa in range(3):
                try:
                    r = cli.get(
                        url,
                        headers={"Accept": "application/json", "Cache-Control": "no-cache"},
                        timeout=45,
                    )
                    if r.status_code == 404:
                        dados = []
                        break
                    if r.status_code == 304:
                        # Alguns proxies/CDNs do BCB devolvem 304 em blocos maiores; cai para blocos menores se falhar.
                        raise httpx.HTTPStatusError("304 sem corpo", request=r.request, response=r)
                    r.raise_for_status()
                    dados = r.json()
                    break
                except Exception as e:  # noqa: BLE001
                    ultimo_erro = e
                    time.sleep(1.0 * (tentativa + 1))

            if dados is None:
                # Fallback: dividir o bloco ano a ano se o bloco multi-ano falhou (ex: 304 ou timeout do BCB).
                if d_ini.year < d_fim.year:
                    for sub_ini, sub_fim in _blocos_datas(d_ini, d_fim, bloco_anos=1):
                        for d, v in baixar_bcb_sgs(cli, codigo_sgs, sub_ini, sub_fim, bloco_anos=1, usar_cache=usar_cache):
                            por_dia[d] = v
                    continue
                raise RuntimeError(f"Falha ao baixar BCB SGS {codigo_sgs} ({d_ini}..{d_fim}): {ultimo_erro}") from ultimo_erro

            if usar_cache and dados:
                arq.write_text(json.dumps(dados), encoding="utf-8")

        for item in dados or []:
            d = _parse_data_flex(item["data"])
            if inicio <= d <= fim:
                por_dia[d] = _parse_float(item["valor"])

    return sorted(por_dia.items())


def compor_indice_diario(taxas_pct_dia: list[tuple[date, float]], base: float = 1.0) -> list[tuple[date, float]]:
    """Compõe série de taxas diárias em % (`SGS 12`) em índice acumulado com base no primeiro dia.

    Nota: a taxa do dia `d` compõe o nível em `d`, começando em `base` antes do primeiro dia ou no primeiro dia.
    Para preservar exatidão na razão `nivel[d2] / nivel[d1] = prod_{d1 < d <= d2} (1 + taxa_d / 100)`,
    cada dia `d` recebe o fator acumulado incluindo `taxa_d`.
    """
    if not taxas_pct_dia:
        return []
    fator = base
    out: list[tuple[date, float]] = []
    for d, taxa in sorted(taxas_pct_dia):
        fator *= 1.0 + taxa / 100.0
        out.append((d, fator))
    return out


def gravar_benchmark(
    c: sqlite3.Connection,
    codigo: str,
    pontos: list[tuple[date, float]],
    origem: str,
    qualidade: str,
) -> int:
    if not pontos:
        return 0
    c.executemany(
        "INSERT OR REPLACE INTO benchmarks (codigo, dia, nivel, origem, qualidade) VALUES (?, ?, ?, ?, ?)",
        [(codigo, d.isoformat(), float(v), origem, qualidade) for d, v in pontos],
    )
    c.commit()
    return len(pontos)


def atualizar_cdi(c: sqlite3.Connection, cli: httpx.Client, inicio: date, fim: date) -> dict:
    taxas = baixar_bcb_sgs(cli, 12, inicio, fim)
    indice = compor_indice_diario(taxas, base=1.0)
    n = gravar_benchmark(c, "CDI", indice, "bcb:sgs:12", "oficial")
    return {
        "codigo": "CDI",
        "qualidade": "oficial",
        "pontos": n,
        "inicio": indice[0][0].isoformat() if indice else None,
        "fim": indice[-1][0].isoformat() if indice else None,
    }


def atualizar_selic_meta(c: sqlite3.Connection, cli: httpx.Client, inicio: date, fim: date) -> dict:
    limite = min(fim, date.today())
    pts = baixar_bcb_sgs(cli, 432, inicio, limite)
    pts = [(d, v) for d, v in pts if d <= limite]
    n = gravar_benchmark(c, "SELIC_META", pts, "bcb:sgs:432", "oficial")
    return {
        "codigo": "SELIC_META",
        "qualidade": "oficial",
        "pontos": n,
        "inicio": pts[0][0].isoformat() if pts else None,
        "fim": pts[-1][0].isoformat() if pts else None,
    }


def ler_csv_manual(caminho: Path) -> list[tuple[date, float]]:
    """Lê CSV `data;nivel` (ou separado por vírgula) exportado manualmente da B3."""
    texto = caminho.read_text(encoding="utf-8-sig")
    linhas = [ln.strip() for ln in texto.splitlines() if ln.strip()]
    if not linhas:
        return []
    delim = ";" if ";" in linhas[0] else ","
    pts: dict[date, float] = {}
    for row in csv.reader(linhas, delimiter=delim):
        if len(row) < 2:
            continue
        c0, c1 = row[0].strip(), row[1].strip()
        if not c0 or not c0[0].isdigit():
            continue  # cabeçalho
        d = _parse_data_flex(c0)
        v = _parse_float(c1)
        if v > 0:
            pts[d] = v
    return sorted(pts.items())


def importar_csv_manual(c: sqlite3.Connection, codigo: str, caminho: Path) -> dict:
    pts = ler_csv_manual(caminho)
    n = gravar_benchmark(c, codigo.upper(), pts, f"manual:{caminho.name}", "oficial_manual")
    return {
        "codigo": codigo.upper(),
        "qualidade": "oficial_manual",
        "arquivo": str(caminho),
        "pontos": n,
        "inicio": pts[0][0].isoformat() if pts else None,
        "fim": pts[-1][0].isoformat() if pts else None,
    }


def importar_manuais_pasta(c: sqlite3.Connection, pasta: Path | None = None) -> dict[str, dict]:
    d = pasta or benchmarks_dir()
    out: dict[str, dict] = {}
    for cod in BENCHMARKS_BOLSA:
        arq = d / f"{cod}.csv"
        if arq.exists():
            out[cod] = importar_csv_manual(c, cod, arq)
    return out


def atualizar_etfs_cotahist(
    c: sqlite3.Connection,
    cli: httpx.Client | None,
    anos: Iterable[int],
    *,
    pasta_cache: Path | None = None,
    forcar: bool = False,
) -> dict[str, dict]:
    """Extrai séries diárias de fechamento dos ETFs proxy (BOVA11, SMAL11, DIVO11) do COTAHIST da B3."""
    import io
    import zipfile

    pasta = pasta_cache or (cache_dir() / "cotahist")
    pasta.mkdir(parents=True, exist_ok=True)
    ticker_para_codigo = {tk: cod for cod, tk in ETF_POR_BENCHMARK.items()}
    alvos_bytes = tuple(tk.encode("latin-1") for tk in ticker_para_codigo)
    por_codigo: dict[str, dict[date, float]] = {cod: {} for cod in ETF_POR_BENCHMARK}
    hoje = date.today()

    for ano in sorted(set(anos)):
        nome = cotahist.nome_anual(ano)
        dest = pasta / nome
        raw: bytes | None = None
        ja_atual = dest.exists() and (
            ano < hoje.year or date.fromtimestamp(dest.stat().st_mtime) == hoje
        )
        if ja_atual and not forcar:
            raw = dest.read_bytes()
        elif cli is not None:
            raw = cotahist.baixar(nome, cli)
            if raw:
                dest.write_bytes(raw)
        elif dest.exists():
            raw = dest.read_bytes()

        if not raw:
            log.warning("COTAHIST %s indisponível", nome)
            continue

        # Pré-filtro em bytes mantém o parser oficial `cotahist.parse_linha` mas evita parsear milhões de opções/ações
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            for membro in zf.namelist():
                with zf.open(membro) as f:
                    for raw_ln in f:
                        if not raw_ln.startswith(b"01"):
                            continue
                        if not any(tkb in raw_ln[12:24] for tkb in alvos_bytes):
                            continue
                        p = cotahist.parse_linha(raw_ln.decode("latin-1").rstrip("\r\n"))
                        if p is None or p.tpmerc != "010":
                            continue
                        cod = ticker_para_codigo.get(p.ticker)
                        if cod and p.fechamento > 0:
                            fech = p.fechamento / p.fatcot if p.fatcot > 1 else p.fechamento
                            por_codigo[cod][p.data] = float(fech)
        log.info("COTAHIST %d processado", ano)

    out: dict[str, dict] = {}
    for cod, tk in ETF_POR_BENCHMARK.items():
        pts = sorted(por_codigo[cod].items())
        n = gravar_benchmark(c, cod, pts, f"cotahist:{tk}", "proxy_etf")
        out[cod] = {
            "codigo": cod,
            "etf": tk,
            "qualidade": "proxy_etf",
            "pontos": n,
            "inicio": pts[0][0].isoformat() if pts else None,
            "fim": pts[-1][0].isoformat() if pts else None,
        }
    return out


def _ler_benchmark_qualidade(
    c: sqlite3.Connection,
    codigo: str,
    qualidade: str,
    inicio: date | None = None,
    fim: date | None = None,
) -> list[tuple[date, float]]:
    sql = "SELECT dia, nivel FROM benchmarks WHERE codigo = ? AND qualidade = ?"
    params: list = [codigo, qualidade]
    if inicio is not None:
        sql += " AND dia >= ?"
        params.append(inicio.isoformat())
    if fim is not None:
        sql += " AND dia <= ?"
        params.append(fim.isoformat())
    sql += " ORDER BY dia ASC"
    return [(date.fromisoformat(r["dia"]), float(r["nivel"])) for r in c.execute(sql, params)]


def _cobre_janela(pts: list[tuple[date, float]], inicio: date, fim: date, tolerancia_dias: int = 12) -> bool:
    if len(pts) < 2:
        return False
    return (pts[0][0] - inicio).days <= tolerancia_dias and (fim - pts[-1][0]).days <= tolerancia_dias


def serie_benchmark(
    c: sqlite3.Connection,
    codigo: str,
    inicio: date,
    fim: date,
) -> tuple[list[tuple[date, float]], str]:
    """Devolve `(pontos, qualidade)` para `codigo` na janela `[inicio, fim]` (ADR 004 §4.3, §4.8).

    Preferência para bolsa (IBOV/SMLL/IDIV): `oficial_manual` se cobrir a janela inteira;
    senão `proxy_etf` se cobrir a janela inteira; senão `([], '')`.
    Para CDI e SELIC_META: `oficial`.
    """
    cod = codigo.upper()
    if cod in ("CDI", "SELIC_META"):
        pts = _ler_benchmark_qualidade(c, cod, "oficial")
        if _cobre_janela(pts, inicio, fim):
            filtrados = [(d, v) for d, v in pts if d <= fim]
            anteriores = [p for p in filtrados if p[0] < inicio]
            dentro = [p for p in filtrados if p[0] >= inicio]
            return ([anteriores[-1], *dentro] if anteriores else dentro), "oficial"
        return [], ""

    for qual in ("oficial_manual", "proxy_etf"):
        pts = _ler_benchmark_qualidade(c, cod, qual)
        if _cobre_janela(pts, inicio, fim):
            # Inclui um ponto anterior a `inicio` (se existir) para permitir alinhamento <= data da primeira cota.
            filtrados = [(d, v) for d, v in pts if d <= fim]
            anteriores = [p for p in filtrados if p[0] < inicio]
            dentro = [p for p in filtrados if p[0] >= inicio]
            if anteriores:
                return [anteriores[-1], *dentro], qual
            return dentro, qual

    return [], ""


def serie_benchmark_completa(c: sqlite3.Connection, codigo: str) -> tuple[list[tuple[date, float]], str]:
    """Devolve a série completa disponível de `codigo`, priorizando `oficial` > `oficial_manual` > `proxy_etf`."""
    cod = codigo.upper()
    ordem = ("oficial",) if cod in ("CDI", "SELIC_META") else ("oficial_manual", "proxy_etf")
    for qual in ordem:
        pts = _ler_benchmark_qualidade(c, cod, qual)
        if pts:
            return pts, qual
    return [], ""


def medir_diferenca_proxy_2025(c: sqlite3.Connection) -> dict[str, dict]:
    """Mede a diferença entre proxy ETF e retorno oficial de 2025 (t1) e a data de início de cada ETF."""
    out: dict[str, dict] = {}
    for cod, tk in ETF_POR_BENCHMARK.items():
        pts = _ler_benchmark_qualidade(c, cod, "proxy_etf")
        if not pts:
            out[cod] = {"etf": tk, "disponivel": False, "motivo": "sem dados proxy_etf"}
            continue
        d24 = [(d, v) for d, v in pts if d.year == 2024]
        d25 = [(d, v) for d, v in pts if d.year == 2025]
        ret_proxy = (d25[-1][1] / d24[-1][1] - 1.0) if (d24 and d25 and d24[-1][1] > 0) else None
        ret_oficial = OFICIAL_2025.get(cod)
        diff_pp = round((ret_proxy - ret_oficial) * 100, 2) if (ret_proxy is not None and ret_oficial is not None) else None
        out[cod] = {
            "etf": tk,
            "disponivel": True,
            "inicio_serie": pts[0][0].isoformat(),
            "fim_serie": pts[-1][0].isoformat(),
            "pregoes": len(pts),
            "ret_proxy_2025": round(ret_proxy, 6) if ret_proxy is not None else None,
            "ret_oficial_2025": ret_oficial,
            "diferenca_pp": diff_pp,
            "data_base_2024": d24[-1][0].isoformat() if d24 else None,
            "data_fim_2025": d25[-1][0].isoformat() if d25 else None,
        }
    return out
