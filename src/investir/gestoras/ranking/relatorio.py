"""Geração de relatório Markdown reproduzível do ranking histórico com drawdown (ADR 004 §4, issue #49)."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from . import benchmarks as B
from . import score as S

MANDATO_TITULO = {
    "long_only": "Long Only (Ações)",
    "long_bias": "Long Bias",
    "long_short": "Long Short (Neutro / Direcional)",
    "macro": "Macro (Multimercado)",
}


def _pct(v: float | None, casas: int = 1, sinal: bool = False) -> str:
    if v is None:
        return "—"
    fmt = f"{{:{'+' if sinal else ''}.{casas}f}}%"
    return fmt.format(v * 100.0)


def _num(v: float | None, casas: int = 2) -> str:
    if v is None:
        return "—"
    return f"{v:.{casas}f}"


def _fmt_cnpj(c: str) -> str:
    if len(c) == 14:
        return f"{c[:2]}.{c[2:5]}.{c[5:8]}/{c[8:12]}-{c[12:]}"
    return c


def _m(item: dict, janela: str, metrica: str) -> dict:
    return item.get("metricas", {}).get(janela, {}).get(metrica) or {}


def _mv(item: dict, janela: str, metrica: str) -> float | None:
    return _m(item, janela, metrica).get("valor")


def _fmt_dd(item: dict, janela: str, metrica: str = "max_drawdown") -> str:
    d = _m(item, janela, metrica)
    v = d.get("valor")
    if v is None:
        return "—"
    extra = ""
    mot = d.get("motivo") or ""
    if mot.startswith("{"):
        try:
            j = json.loads(mot)
            if j.get("pico_em") and j.get("vale_em"):
                extra = f" ({j['pico_em']}→{j['vale_em']})"
        except json.JSONDecodeError:
            pass
    return f"{_pct(v, 1)}{extra}"


def _fmt_rec(item: dict, janela: str) -> str:
    d = _m(item, janela, "recuperacao_dias")
    v = d.get("valor")
    if v is None:
        mot = d.get("motivo") or ""
        if mot.startswith("nao_recuperado"):
            return "não recuperado"
        return "—"
    return f"{int(round(v))}d"


_RE_MARCA = re.compile(re.escape(S.MARCA_ENCERROU_JANELA) + r" \(\d+ de \d+ meses\)")


def _marca_janela(item: dict, janela: str) -> str:
    """Marcador `encerrou na janela (N de M meses)` das métricas parciais de janela fixa (issue #161)."""
    for d in item.get("metricas", {}).get(janela, {}).values():
        m = _RE_MARCA.search(d.get("motivo") or "")
        if m:
            return m.group(0)
    return ""


def _par_janela(item: dict, janela: str) -> str:
    cg = _mv(item, janela, "cagr")
    exv = _mv(item, janela, "excesso")
    if cg is None and exv is None:
        return "—"
    marca = _marca_janela(item, janela)
    return f"{_pct(cg, 1)} / {_pct(exv, 1, True)}" + (f" ⚠ *{marca}*" if marca else "")


def _fmt_ic(item: dict, janela: str) -> str:
    d = _m(item, janela, "excesso")
    lo, hi = d.get("ic_baixo"), d.get("ic_alto")
    if lo is None or hi is None:
        return "—"
    return f"[{_pct(lo, 1, True)}, {_pct(hi, 1, True)}]"


def gerar_relatorio(
    c: sqlite3.Connection,
    execucao: int,
    saida_md: Path | None = None,
    *,
    comando: str | None = None,
    incluir_cadastro_encerrados: bool = True,
) -> str:
    """Gera o relatório Markdown completo de uma execução do ranking."""
    ex = c.execute("SELECT * FROM execucoes WHERE id = ?", (execucao,)).fetchone()
    if ex is None:
        raise KeyError(f"execução {execucao} não encontrada em ranking.sqlite")
    params = json.loads(ex["parametros"])
    resumo = json.loads(ex["resumo"])
    corte = ex["corte"]

    arqs = c.execute(
        "SELECT COUNT(*) AS n, MIN(competencia) AS cmin, MAX(competencia) AS cmax FROM arquivos WHERE competencia LIKE 'inf:%'"
    ).fetchone()
    diff_proxy = resumo.get("diferenca_proxy_2025") or B.medir_diferenca_proxy_2025(c)
    regimes_det = params.get("regimes_detectados") or []

    linhas: list[str] = []
    linhas.append(f"# Ranking Histórico de Gestores com Análise de Drawdown (corte {corte})")
    linhas.append("")
    linhas.append("> Relatório gerado automaticamente pelo módulo `investir.gestoras.ranking` (ADR 004 §4, missão #38 / t5).")
    linhas.append("> Comparações ocorrem **estritamente dentro do mesmo mandato/benchmark**. Nunca há ranking global nem combinação entre performance e qualidade de tese/fonte.")
    linhas.append("")

    # 1. Reprodutibilidade e parâmetros
    linhas.append("## 1. Proveniência e Reprodutibilidade")
    linhas.append("")
    linhas.append(f"- **Execução:** `#{execucao}` (`{ex['ts']}`)")
    linhas.append(f"- **Corte (último mês fechado):** `{corte}`")
    linhas.append(f"- **SHA das entradas (`entradas_sha`):** `{ex['entradas_sha']}`")
    linhas.append(f"- **Arquivos INF_DIARIO ingeridos:** `{arqs['n']}` (`{arqs['cmin']}` até `{arqs['cmax']}`)")
    v_univ = resumo.get("veiculos_universo") or resumo.get("veiculos_analisados", 0)
    linhas.append(
        f"- **Veículos no universo (cadastro + mapeados):** `{v_univ}` (`{resumo.get('veiculos_analisados', 0)}` analisados) · "
        f"**Estratégias de referência avaliadas:** `{resumo.get('estrategias_referencia', 0)}`"
    )
    bp = params.get("bootstrap", {})
    linhas.append(
        f"- **Parâmetros:** janelas `{params.get('janelas_meses')}` meses; cobertura `>= {int(params.get('cobertura', {}).get('min_fracao_meses', 0.95)*100)}%` meses e buraco `<= {params.get('cobertura', {}).get('max_buraco_uteis', 10)}` dias úteis; "
        f"bootstrap em blocos de `{bp.get('bloco', 6)}` meses (`{bp.get('n_amostras', 2000)}` reamostragens, semente `{bp.get('semente', 38)}`, IC `{int(bp.get('confianca', 0.9)*100)}%`); "
        f"score exige `n >= {params.get('score_min_meses', 36)}` meses e grupo `>= {params.get('score_grupo_min', 5)}` estratégias no mandato."
    )
    if comando:
        linhas.append("")
        linhas.append("Comando de reprodução:")
        linhas.append("")
        linhas.append("```bash")
        linhas.append(comando)
        linhas.append("```")
    linhas.append("")

    # 2. Benchmarks e validação do proxy ETF
    linhas.append("## 2. Benchmarks e Validação de Proxy ETF (COTAHIST vs Oficial B3 2025)")
    linhas.append("")
    linhas.append(
        "Regra (ADR 004 §4.3): `CDI` vem do BCB SGS 12 (`oficial`); `SELIC_META` vem do BCB SGS 432 (`oficial`); "
        "`IBOV`, `SMLL` e `IDIV` usam CSV manual da B3 (`oficial_manual`) se cobrir a janela inteira, senão o ETF do COTAHIST (`proxy_etf`), rotulado em toda métrica. "
        "O proxy ETF carrega taxa de administração e erro de aderência; a tabela abaixo mede o desvio real em 2025 contra os números oficiais conferidos na t1."
    )
    linhas.append("")
    linhas.append("| Benchmark | ETF Proxy | Início no COTAHIST | Fim no COTAHIST | Pregões | Retorno Proxy 2025 | Oficial B3 2025 (t1) | Diferença (p.p.) |")
    linhas.append("|---|---|---|---|---:|---:|---:|---:|")
    for cod in ("IBOV", "SMLL", "IDIV"):
        dp = diff_proxy.get(cod) or {}
        if dp.get("disponivel"):
            diff_s = f"{dp['diferenca_pp']:+.2f}" if dp.get("diferenca_pp") is not None else "—"
            linhas.append(
                f"| `{cod}` | `{dp['etf']}` | {dp.get('inicio_serie') or '—'} | {dp.get('fim_serie') or '—'} | {dp.get('pregoes', 0)} | "
                f"{_pct(dp.get('ret_proxy_2025'), 2)} | {_pct(dp.get('ret_oficial_2025'), 2)} | {diff_s} |"
            )
        else:
            linhas.append(f"| `{cod}` | `{dp.get('etf', '—')}` | — | — | 0 | — | {_pct(B.OFICIAL_2025.get(cod), 2)} | indisponível |")
    linhas.append("")

    # Regimes detectados nos dados
    linhas.append("### Regimes de Stress e Regimes Definidos pelos Dados")
    linhas.append("")
    linhas.append("| Regime | Tipo | Início | Fim (Vale / Término) | Detalhe |")
    linhas.append("|---|---|---|---|---|")
    for rg in regimes_det:
        det = ""
        if rg.get("tipo") == "queda_ibov":
            rec = rg.get("recuperado_em") or "não recuperado"
            det = f"queda IBOV `{_pct(rg.get('queda'), 1)}`, recuperação: {rec}"
        elif rg.get("tipo") == "juro_alto":
            det = f"Selic média `{rg.get('media_selic'):.2f}%`, máx `{rg.get('max_selic'):.2f}%`"
        else:
            det = "janela de calendário (ADR 004 §4.6)"
        linhas.append(f"| `{rg['nome']}` | {rg['tipo']} | {rg['inicio']} | {rg['fim']} | {det} |")
    linhas.append("")

    # 3. Rankings por mandato
    linhas.append("## 3. Rankings por Mandato (Veículos de Referência)")
    linhas.append("")
    linhas.append(
        "> **Separação e Fator de Reputação:** `Score` (0–100) mede exclusivamente performance histórica dentro do mandato (média simples de 5 percentis com pesos iguais). "
        "Qualidade de tese e saúde de fonte vivem em módulos/tabelas separados e nunca entram aqui. "
        "O `Fator` exibido (`0,8 + 0,4 × score/100` se confiança ∈ `{alta, media}`, senão `1,0`) é apenas a projeção compatível documentada (ADR 004 §4.1); a troca em produção permanece desligada por padrão."
    )
    linhas.append("")

    stress_nomes = [r["nome"] for r in regimes_det if r["tipo"] == "stress_nomeado"]
    quedas_nomes = [r["nome"] for r in regimes_det if r["tipo"] == "queda_ibov"]
    juros_nomes = [r["nome"] for r in regimes_det if r["tipo"] == "juro_alto"]

    encerrados_lista: list[dict] = []
    sem_score_lista: list[dict] = []

    for mandato in S.MANDATOS_ORDEM:
        itens = S.tabela(c, execucao, mandato)
        if not itens:
            continue
        ativos_json = [it for it in itens if it["origem"] == "veiculos.json"]
        encerrados_cad = [it for it in itens if it["origem"] == "cadastro" and it["cancelado_em"]]
        encerrados_lista.extend([it for it in itens if it["cancelado_em"]])
        sem_score_lista.extend([it for it in ativos_json if it["score"] is None])

        # Exibir na tabela principal: estratégias de veiculos.json + encerrados do cadastro que obtiveram score
        visiveis = [
            it for it in itens
            if it["origem"] == "veiculos.json"
            or (it["score"] is not None)
        ]

        linhas.append(f"### 3.{S.MANDATOS_ORDEM.index(mandato) + 1}. {MANDATO_TITULO[mandato]} (`{mandato}`)")
        linhas.append("")
        n_com = sum(1 for it in itens if it["score"] is not None)
        n_grp = itens[0]["n_grupo"] if itens else 0
        linhas.append(
            f"Total no mandato: `{len(itens)}` estratégias (`{len(ativos_json)}` mapeadas em `veiculos.json`, `{len(encerrados_cad)}` encerradas via cadastro CVM) · "
            f"Elegíveis (janela completa ≥ 36m): `{n_grp}` · Com score: `{n_com}`."
        )
        linhas.append("")

        # 3.x.a Tabela principal (retorno, excesso, score, confiança)
        linhas.append("#### Performance, Excesso e Score")
        linhas.append("")
        linhas.append(
            "| Pos | Estratégia | Veículo (CNPJ) | Bench (qual.) | Meses | Conf. | Score | Fator | "
            "CAGR 1a / Exc | CAGR 3a / Exc | CAGR 5a / Exc | CAGR 10a / Exc | Desde Início (CAGR / Exc) | IC 90% Excesso |"
        )
        linhas.append("|---:|---|---|---|---:|---|---:|---:|---|---|---|---|---|---|")
        for it in visiveis:
            pos = str(it["posicao"]) if it["posicao"] is not None else "—"
            est_rot = f"`{it['estrategia']}`" + (" *(enc.)*" if it["cancelado_em"] else "")
            v_rot = _fmt_cnpj(it["cnpj_classe"]) + (f":{it['id_subclasse']}" if it["id_subclasse"] else "")
            bq = _m(it, "60m", "excesso").get("benchmark_qualidade") or _m(it, "36m", "excesso").get("benchmark_qualidade") or _m(it, "desde_inicio", "excesso").get("benchmark_qualidade") or "—"
            n_m = _m(it, "desde_inicio", "cagr").get("n_meses")
            n_ms = str(n_m) if n_m is not None else "0"
            sc = _num(it["score"], 1) if it["score"] is not None else "—"
            fat = _num(it["fator_reputacao_derivado"], 3)

            def _par(j: str) -> str:
                return _par_janela(it, j)

            # IC 90% da janela principal (desde_inicio se ok, senão 60m/36m)
            ic_s = _fmt_ic(it, "desde_inicio")
            if ic_s == "—":
                ic_s = _fmt_ic(it, "60m") if _fmt_ic(it, "60m") != "—" else _fmt_ic(it, "36m")

            linhas.append(
                f"| {pos} | {est_rot} | `{v_rot}` | `{it['benchmark']}` ({bq}) | {n_ms} | {it['confianca']} | **{sc}** | {fat} | "
                f"{_par('12m')} | {_par('36m')} | {_par('60m')} | {_par('120m')} | {_par('desde_inicio')} | {ic_s} |"
            )
        linhas.append("")

        # 3.x.b Tabela de Drawdown, Risco e Consistência (desde início)
        linhas.append("#### Análise de Drawdown, Captura, Risco e Janelas Móveis (Desde Início)")
        linhas.append("")
        if mandato in ("long_only", "long_bias"):
            linhas.append(
                "| Estratégia | Max Drawdown (pico→vale) | Recuperação | DD Relativo | Cap. Alta | Cap. Baixa | % Meses > Bench | Vol. a.a. | Sortino | Roll 12m (% >0 / med / p10) | Roll 36m (% >0 / med / p10) | Beta |"
            )
            linhas.append("|---|---|---:|---|---:|---:|---:|---:|---:|---|---|---:|")
        elif mandato == "long_short":
            linhas.append(
                "| Estratégia | Max Drawdown (pico→vale) | Recuperação | % Meses > CDI | Cap. Alta (IBOV) | Cap. Baixa (IBOV) | Vol. a.a. | Sortino | Roll 12m (% >0 / med / p10) | Roll 36m (% >0 / med / p10) | Beta IBOV |"
            )
            linhas.append("|---|---|---:|---:|---:|---:|---:|---:|---|---|---:|")
        else:
            linhas.append(
                "| Estratégia | Max Drawdown (pico→vale) | Recuperação | % Meses > CDI | Vol. a.a. | Sortino | Roll 12m (% >0 / med / p10) | Roll 36m (% >0 / med / p10) |"
            )
            linhas.append("|---|---|---:|---:|---:|---:|---|---|")

        for it in visiveis:
            j = "desde_inicio"
            dd_s = _fmt_dd(it, j, "max_drawdown")
            rec_s = _fmt_rec(it, j)
            vol_s = _pct(_mv(it, j, "vol"), 1)
            sort_s = _num(_mv(it, j, "sortino"), 2)
            pma_s = _pct(_mv(it, j, "pct_meses_acima"), 1)

            def _rol(jm: int) -> str:
                p = _mv(it, j, f"rolling{jm}_pct_excesso")
                md = _mv(it, j, f"rolling{jm}_mediana")
                p10 = _mv(it, j, f"rolling{jm}_p10")
                if p is None:
                    return "—"
                return f"{_pct(p, 0)} / {_pct(md, 1, True)} / {_pct(p10, 1, True)}"

            r12_s, r36_s = _rol(12), _rol(36)
            if mandato in ("long_only", "long_bias"):
                ddr_s = _fmt_dd(it, j, "drawdown_relativo")
                ca_s = _num(_mv(it, j, "captura_alta"), 2)
                cb_s = _num(_mv(it, j, "captura_baixa"), 2)
                bt_s = _num(_mv(it, j, "beta"), 2)
                linhas.append(
                    f"| `{it['estrategia']}` | {dd_s} | {rec_s} | {ddr_s} | {ca_s} | {cb_s} | {pma_s} | {vol_s} | {sort_s} | {r12_s} | {r36_s} | {bt_s} |"
                )
            elif mandato == "long_short":
                ca_s = _num(_mv(it, j, "captura_alta"), 2)
                cb_s = _num(_mv(it, j, "captura_baixa"), 2)
                bt_s = _num(_mv(it, j, "beta"), 2)
                linhas.append(
                    f"| `{it['estrategia']}` | {dd_s} | {rec_s} | {pma_s} | {ca_s} | {cb_s} | {vol_s} | {sort_s} | {r12_s} | {r36_s} | {bt_s} |"
                )
            else:
                linhas.append(
                    f"| `{it['estrategia']}` | {dd_s} | {rec_s} | {pma_s} | {vol_s} | {sort_s} | {r12_s} | {r36_s} |"
                )
        linhas.append("")

        # 3.x.c Componentes do Score (para estratégias com score)
        ranq = [it for it in visiveis if it["score"] is not None]
        if ranq:
            linhas.append("#### Componentes do Score (Pesos Iguais — Valor e Percentil no Mandato)")
            linhas.append("")
            linhas.append("| Pos | Estratégia | Score | Excesso (val / p) | Rolling (val / p) | Proteção (val / p) | Drawdown (val / p) | Sortino (val / p) |")
            linhas.append("|---:|---|---:|---|---|---|---|---|")
            for it in ranq:
                cs = list(it["componentes"].items())
                celulas = []
                for nome_c, dado_c in cs:
                    v = dado_c.get("valor")
                    p = dado_c.get("percentil")
                    if v is None:
                        celulas.append("—")
                    elif "captura" in nome_c or "sortino" in nome_c:
                        celulas.append(f"{_num(v, 2)} (p={_num(p*100 if p is not None else None, 0)})")
                    else:
                        celulas.append(f"{_pct(v, 1, nome_c.startswith('excesso'))} (p={_num(p*100 if p is not None else None, 0)})")
                while len(celulas) < 5:
                    celulas.append("—")
                linhas.append(
                    f"| {it['posicao']} | `{it['estrategia']}` | **{it['score']:.1f}** | " + " | ".join(celulas[:5]) + " |"
                )
            linhas.append("")

        # 3.x.d Stress e Regimes (2020, 2021-22, 2024 + últimas 3 quedas IBOV + últimos 2 juros altos)
        col_regimes = stress_nomes + quedas_nomes[-3:] + juros_nomes[-2:]
        if col_regimes:
            linhas.append("#### Stress Históricos e Regimes de Mercado (Retorno / Excesso / Max DD)")
            linhas.append("")
            cab = "| Estratégia | " + " | ".join(f"`{r.removeprefix('regime:')}`" for r in col_regimes) + " |"
            sep = "|---|" + "|".join("---" for _ in col_regimes) + "|"
            linhas.append(cab)
            linhas.append(sep)
            for it in visiveis:
                cels = []
                for rn in col_regimes:
                    ret = _mv(it, rn, "retorno")
                    exc = _mv(it, rn, "excesso")
                    dd = _mv(it, rn, "max_drawdown")
                    if ret is None:
                        cels.append("—")
                    else:
                        cels.append(f"{_pct(ret, 1, True)} / {_pct(exc, 1, True)} / {_pct(dd, 1)}")
                linhas.append(f"| `{it['estrategia']}` | " + " | ".join(cels) + " |")
            linhas.append("")

    # 4. Controle de sobrevivência e cobertura
    linhas.append("## 4. Sobrevivência, Fundos Encerrados e Cobertura Insuficiente")
    linhas.append("")
    linhas.append(
        "> **Limite declarado (ADR 004 §4.7):** o registro de gestoras foi montado em 2026 com casas ativas hoje. "
        "O viés de seleção de gestoras (casas extintas antes de 2026) não é corrigido; apenas o viés entre fundos das 32 casas listadas é controlado pela inclusão das classes canceladas do cadastro CVM (`cad_fi.csv` e `registro_fundo_classe.zip`). "
        "Para fundos encerrados antigos sem CDA histórica carregada (`BLC_2`), múltiplos feeders de uma mesma estratégia **inteiramente descontinuada** "
        "(sem veículo vivo para comparar) podem constar individualmente na tabela abaixo."
    )
    linhas.append("")
    linhas.append(
        "> **Feeders encerrados e janelas truncadas (ADR 004 §4.2/§4.8, emenda da issue #161):** um fundo encerrado do cadastro que replica um veículo vivo "
        "da mesma gestora (feeder com master no `BLC_2`, ou mesmo CNPJ de gestor e série de retornos diários praticamente idêntica no período comum, "
        "limiares versionados em `deduplicacao_feeder_encerrado`) é vinculado a essa estratégia e não disputa o ranking nem conta como estratégia encerrada. "
        "Janela fixa (`12m`, `36m`, `60m`, `120m`) só compõe posição, score e percentil se o veículo cobre a janela inteira até o corte; "
        "quem encerrou no meio mantém as métricas parciais visíveis, marcadas `encerrou na janela (N de M meses)`, fora do grupo elegível. "
        "Fundos encerrados que não são duplicata continuam no universo, na sobrevivência e nesta seção."
    )
    linhas.append("")
    vinc = resumo.get("feeders_encerrados_vinculados") or []
    if vinc:
        linhas.append(f"Feeders encerrados vinculados a estratégias vivas nesta execução: `{len(vinc)}`.")
        linhas.append("")
        linhas.append("| Veículo encerrado | Estratégia viva | Origem do vínculo | Regra |")
        linhas.append("|---|---|---|---|")
        for v in vinc[:40]:
            linhas.append(f"| `{v.get('veiculo')}` | `{v.get('estrategia')}` | {v.get('origem')} | {v.get('regra') or '—'} |")
        if len(vinc) > 40:
            linhas.append(f"| *... +{len(vinc) - 40} vínculos adicionais em `execucoes.resumo`* | | | |")
        linhas.append("")
    surv = resumo.get("sobrevivencia") or {}
    if surv:
        linhas.append("### Taxa de Sobrevivência por Mandato e Janela")
        linhas.append("")
        linhas.append("| Mandato | 12m (vivos ini / enc.) | 36m (vivos ini / enc.) | 60m (vivos ini / enc.) | 120m (vivos ini / enc.) |")
        linhas.append("|---|---|---|---|---|")
        for m in S.MANDATOS_ORDEM:
            sm = surv.get(m) or {}
            cels = []
            for j in ("12m", "36m", "60m", "120m"):
                d = sm.get(j) or {}
                cels.append(f"{d.get('vivos_inicio', 0)} / {d.get('encerrados_na_janela', 0)}")
            linhas.append(f"| `{m}` | " + " | ".join(cels) + " |")
        linhas.append("")

    if incluir_cadastro_encerrados and encerrados_lista:
        com_dados = [e for e in encerrados_lista if (_m(e, "desde_inicio", "cagr").get("n_meses") or 0) >= 6]
        linhas.append(f"### Estratégias Encerradas com Histórico Observado ({len(com_dados)} com ≥ 6 meses de {len(encerrados_lista)} encerradas no universo)")
        linhas.append("")
        if com_dados:
            linhas.append(
                "| Estratégia | Gestora | Mandato | CNPJ | Cancelado em | Meses | CAGR Desde Início | Excesso | Max DD | "
                "36m parcial (CAGR / Exc) | 60m parcial (CAGR / Exc) |"
            )
            linhas.append("|---|---|---|---|---|---:|---:|---:|---:|---|---|")
            for e in sorted(com_dados, key=lambda x: (x["mandato"], -(x["metricas"].get("desde_inicio", {}).get("cagr", {}).get("n_meses") or 0)))[:40]:
                nm = _m(e, "desde_inicio", "cagr").get("n_meses") or 0
                linhas.append(
                    f"| `{e['estrategia']}` | `{e['gestora']}` | `{e['mandato']}` | `{_fmt_cnpj(e['cnpj_classe'])}` | {e['cancelado_em']} | {nm} | "
                    f"{_pct(_mv(e, 'desde_inicio', 'cagr'), 1)} | {_pct(_mv(e, 'desde_inicio', 'excesso'), 1, True)} | {_pct(_mv(e, 'desde_inicio', 'max_drawdown'), 1)} | "
                    f"{_par_janela(e, '36m')} | {_par_janela(e, '60m')} |"
                )
            if len(com_dados) > 40:
                linhas.append(f"| *... +{len(com_dados) - 40} estratégias encerradas adicionais registradas em `ranking.sqlite`* | | | | | | | | | | |")
            linhas.append("")

    if sem_score_lista:
        linhas.append("### Estratégias Mapeadas sem Score (Cobertura Insuficiente ou Grupo Pequeno)")
        linhas.append("")
        linhas.append("| Estratégia | Mandato | Veículo | Meses | Confiança | Motivo / Ressalvas |")
        linhas.append("|---|---|---|---:|---|---|")
        for it in sem_score_lista:
            nm = _m(it, "desde_inicio", "cagr").get("n_meses") or 0
            linhas.append(
                f"| `{it['estrategia']}` | `{it['mandato']}` | `{_fmt_cnpj(it['cnpj_classe'])}` | {nm} | {it['confianca']} | {'; '.join(it['ressalvas']) or '—'} |"
            )
        linhas.append("")

    # 5. Mudanças de equipe e ressalvas
    linhas.append("## 5. Mudanças de Equipe (Datas Públicas) e Ressalvas")
    linhas.append("")
    evs = [dict(r) for r in c.execute("SELECT * FROM eventos_equipe ORDER BY gestora, data")]
    if evs:
        linhas.append("| Gestora | Data | Precisão | Tipo de Fonte | Confirmado | Evento |")
        linhas.append("|---|---|---|---|---|---|")
        for ev in evs:
            conf_s = "sim" if ev["confirmado"] else "não (lead)"
            linhas.append(f"| `{ev['gestora']}` | {ev['data']} | {ev['precisao']} | {ev['fonte_tipo']} | {conf_s} | {ev['evento']} ([fonte]({ev['url']})) |")
        linhas.append("")
    linhas.append("- **Lacuna declarada (t2):** mudanças de equipe da `kinea` não foram pesquisadas; a ausência na tabela acima não indica estabilidade confirmada.")
    linhas.append("- **Anomalias diárias `|r| > 15%`:** quando presentes, são sinalizadas nas ressalvas da estratégia sem apagar nem alterar a série oficial da CVM.")

    # Listar ressalvas relevantes das estratégias de veiculos.json
    com_anomalia = []
    for m in S.MANDATOS_ORDEM:
        for it in S.tabela(c, execucao, m):
            if it["origem"] == "veiculos.json":
                an = [
                    r for r in it["ressalvas"]
                    if "|r| >" in r
                    or "equipe mudou" in r
                    or "regulamento declara" in r
                    or "série da classe interrompida" in r
                ]
                if an:
                    com_anomalia.append((it["estrategia"], an))
    if com_anomalia:
        linhas.append("")
        linhas.append("### Ressalvas Específicas por Estratégia")
        linhas.append("")
        for est, rs in com_anomalia:
            linhas.append(f"- `{est}`: {'; '.join(rs)}")
    linhas.append("")

    texto = "\n".join(linhas)
    if saida_md is not None:
        saida_md.parent.mkdir(parents=True, exist_ok=True)
        saida_md.write_text(texto, encoding="utf-8")
    return texto
