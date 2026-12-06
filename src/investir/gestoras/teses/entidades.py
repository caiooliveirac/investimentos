"""Resolução de nomes de empresas (com ou sem ticker) e extração de menções com parágrafo e página (ADR 004 §5.7)."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Literal

from ... import config
from ...radar.base import TICKER_RE, sem_acento
from ...teses.evidencia import pagina_do_trecho
from ..fontes.empresas import STOPWORDS_NOME, normalizar_nome

_PAGINA_RE = re.compile(r"\[página (\d+)\]")
_NAO_LISTADA_SUFIXOS_RE = re.compile(
    r"\b(?:INC\.?|CORP\.?|CORPORATION|PLC|N\.?V\.?|A\.?G\.?|GMBH|LTD\.?|LIMITED|S\.?A\.?S\.?|"
    r"S\.?R\.?L\.?|LLC|CO\.?|GROUP|TECHNOLOGIES|SEMICONDUCTOR)\b",
    re.I,
)
_NAO_LISTADA_CTX_RE = re.compile(
    r"\b(?:capital\s+fechado|empresa\s+fechada|companhia\s+fechada|estrangeira|listada\s+(?:em|na|nos)|"
    r"bolsa\s+de|nyse|nasdaq|euronext|lse|tsx|tokyo|hong\s+kong)\b",
    re.I,
)
# Palavras comuns em PT-BR/EN que coincidem com nomes de empresas: exigem inicial maiúscula no texto
_PALAVRAS_COMUNS_MAIUSCULA = frozenset({
    "VALE", "VISA", "RUMO", "DIRECIONAL", "CLARO", "VIBRA", "STONE", "META", "PORTO",
    "VIVO", "INTER", "MULTI", "LOCAL", "REAL", "ALTO", "VERDE", "PRIME", "TOTAL",
    "GERAL", "NOVA", "UNIAO", "ATIVO", "ATIVA", "VALOR", "CLASSE", "REDE", "GRUPO",
    "CAMPO", "NORTE", "OURO", "TERRA", "AGUA", "VIDA", "CASA", "MUNDO", "TEMPO",
    "PONTO", "LINHA", "BASE", "MARCA", "FORCA", "FOCO", "PARTE", "MEIO", "APPLE",
    "SHELL", "TARGET", "BLOCK", "MATCH", "UNITY", "ORACLE", "COMPASS", "AURORA",
    "TENDA", "MOVIDA", "MILLS", "VALID", "MOTIVA", "FICO", "INTEL", "ADOBE", "HERMES",
})
_SLUG_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class Entidade:
    id: str
    nome: str
    tickers: tuple[str, ...]
    cnpj: str | None
    pais: str | None
    origem: str


@dataclass(frozen=True)
class Resolucao:
    estado: Literal["resolvida", "ambigua", "nao_listada", "desconhecida"]
    entidade: Entidade | None
    candidatas: tuple[Entidade, ...]
    regra: str


def _slug(texto: str) -> str:
    s = sem_acento(texto).lower()
    s = _SLUG_RE.sub("-", s).strip("-")
    return s[:64] or "entidade"


def _limpar_cnpj(cnpj: str | None) -> str | None:
    if not cnpj:
        return None
    dig = re.sub(r"\D", "", str(cnpj))
    return dig if len(dig) == 14 else (str(cnpj).strip() or None)


def _entity_id_pesquisa(emissor_id: str) -> str:
    if emissor_id.startswith("empresa:"):
        return emissor_id
    if emissor_id.startswith(("cvm:", "sec:")):
        return f"empresa:{emissor_id}"
    return f"empresa:ext:{_slug(emissor_id)}"


def _ro(p: Path) -> sqlite3.Connection | None:
    if not p.is_file():
        return None
    try:
        c = sqlite3.connect(f"file:{p.resolve()}?mode=ro", uri=True, timeout=10)
    except sqlite3.OperationalError:
        return None
    c.row_factory = sqlite3.Row
    return c


class Dicionario:
    """Índice consolidado de entidades vindas de pesquisa, mercado, terminal e apelidos.json."""

    def __init__(self) -> None:
        self._entidades: dict[str, Entidade] = {}
        self._por_ticker: dict[str, list[str]] = defaultdict(list)
        self._por_nome: dict[str, list[str]] = defaultdict(list)
        self._por_cnpj: dict[str, str] = {}
        self._padroes: list[tuple[str, re.Pattern[str], bool]] = []

    @property
    def entidades(self) -> dict[str, Entidade]:
        return dict(self._entidades)

    def _id_preferido(self, a: str, b: str) -> str:
        def _rank(eid: str) -> int:
            if eid.startswith("empresa:cvm:"):
                return 3
            if eid.startswith("empresa:sec:"):
                return 2
            return 1

        return a if _rank(a) >= _rank(b) else b

    def adicionar(self, ent: Entidade, apelidos: tuple[str, ...] = ()) -> Entidade:
        cnpj = _limpar_cnpj(ent.cnpj)
        tickers = tuple(dict.fromkeys(t.strip().upper() for t in ent.tickers if t and t.strip()))

        # Tenta fundir com entidade existente por id, CNPJ ou ticker único
        existente_id: str | None = None
        if ent.id in self._entidades:
            existente_id = ent.id
        elif cnpj and cnpj in self._por_cnpj:
            existente_id = self._por_cnpj[cnpj]
        else:
            for tk in tickers:
                cands = self._por_ticker.get(tk) or []
                if len(cands) == 1:
                    existente_id = cands[0]
                    break

        if existente_id is not None:
            ant = self._entidades[existente_id]
            novo_id = self._id_preferido(ant.id, ent.id)
            merged = Entidade(
                id=novo_id,
                nome=ant.nome if len(ant.nome) >= len(ent.nome) else ent.nome,
                tickers=tuple(dict.fromkeys((*ant.tickers, *tickers))),
                cnpj=_limpar_cnpj(ant.cnpj) or cnpj,
                pais=ant.pais or ent.pais,
                origem=ant.origem if novo_id == ant.id else ent.origem,
            )
            if novo_id != existente_id:
                del self._entidades[existente_id]
                self._renomear_indices(existente_id, novo_id)
            self._entidades[novo_id] = merged
            alvo_id = novo_id
            alvo_ent = merged
        else:
            alvo_ent = Entidade(
                id=ent.id,
                nome=ent.nome,
                tickers=tickers,
                cnpj=cnpj,
                pais=ent.pais,
                origem=ent.origem,
            )
            self._entidades[alvo_ent.id] = alvo_ent
            alvo_id = alvo_ent.id

        if alvo_ent.cnpj:
            self._por_cnpj[alvo_ent.cnpj] = alvo_id
        for tk in alvo_ent.tickers:
            if alvo_id not in self._por_ticker[tk]:
                self._por_ticker[tk].append(alvo_id)

        nomes_para_indexar = [ent.nome, *apelidos]
        for bruto in nomes_para_indexar:
            norm = normalizar_nome(bruto)
            if not norm or len(norm) < 2:
                continue
            if norm in STOPWORDS_NOME:
                continue
            if len(norm) == 2 and norm not in {"B3", "XP", "RD", "NU"}:
                continue
            if alvo_id not in self._por_nome[norm]:
                self._por_nome[norm].append(alvo_id)

        return alvo_ent

    def _renomear_indices(self, antigo: str, novo: str) -> None:
        for mapa in (self._por_ticker, self._por_nome):
            for lista in mapa.values():
                for i, v in enumerate(lista):
                    if v == antigo:
                        lista[i] = novo
                # deduplica mantendo ordem
                dedup = list(dict.fromkeys(lista))
                lista[:] = dedup
        for cnpj, eid in list(self._por_cnpj.items()):
            if eid == antigo:
                self._por_cnpj[cnpj] = novo

    def compilar(self) -> "Dicionario":
        self._padroes = []
        # Ordena do nome mais longo para o mais curto para preferir correspondências específicas
        for norm in sorted(self._por_nome, key=lambda s: (-len(s), s)):
            curto = len(norm) <= 3
            rx = re.compile(rf"(?<![A-Z0-9]){re.escape(norm)}(?![A-Z0-9])")
            self._padroes.append((norm, rx, curto))
        return self

    def por_ticker(self, ticker: str) -> list[Entidade]:
        ids = self._por_ticker.get(ticker.strip().upper(), [])
        return [self._entidades[i] for i in ids if i in self._entidades]

    def por_nome(self, norm: str) -> list[Entidade]:
        ids = self._por_nome.get(norm, [])
        return [self._entidades[i] for i in ids if i in self._entidades]


def _carregar_apelidos_json() -> list[dict]:
    bruto = (files("investir.gestoras.teses") / "apelidos.json").read_text(encoding="utf-8")
    return json.loads(bruto).get("entidades", [])


def dicionario(
    cp: sqlite3.Connection | None = None,
    cm: sqlite3.Connection | None = None,
    ct: sqlite3.Connection | None = None,
    *,
    home: Path | None = None,
    incluir_apelidos: bool = True,
) -> Dicionario:
    """Carrega entidades de `pesquisa.emissores`, `mercado.emissores`, `terminal.nos` e `apelidos.json`."""
    base = home or config.home()
    fechar: list[sqlite3.Connection] = []
    if cp is None:
        cp = _ro(base / "pesquisa" / "pesquisa.sqlite")
        if cp is not None:
            fechar.append(cp)
    if cm is None:
        cm = _ro(base / "mercado.sqlite")
        if cm is not None:
            fechar.append(cm)
    if ct is None:
        ct = _ro(base / "terminal" / "terminal.sqlite")
        if ct is not None:
            fechar.append(ct)

    dic = Dicionario()
    try:
        # 1. pesquisa.sqlite:emissores (tem os ids oficiais cvm:<cd> e sec:<cik>)
        if cp is not None:
            try:
                for r in cp.execute("SELECT id, nome, pais, cnpj, cik, tickers FROM emissores"):
                    tks = tuple(json.loads(r["tickers"] or "[]"))
                    dic.adicionar(
                        Entidade(
                            id=_entity_id_pesquisa(r["id"]),
                            nome=r["nome"],
                            tickers=tks,
                            cnpj=r["cnpj"],
                            pais=r["pais"],
                            origem="pesquisa.emissores",
                        )
                    )
            except sqlite3.OperationalError:
                pass

        # 2. mercado.sqlite:emissores e ativos (ações B3)
        if cm is not None:
            try:
                for r in cm.execute("SELECT ticker, cnpj, nome FROM emissores"):
                    tk = (r["ticker"] or "").strip().upper()
                    nome = (r["nome"] or tk).strip()
                    cnpj = _limpar_cnpj(r["cnpj"])
                    eid = f"empresa:ext:{_slug(nome or tk)}"
                    dic.adicionar(
                        Entidade(id=eid, nome=nome, tickers=(tk,) if tk else (), cnpj=cnpj, pais="BR", origem="mercado.emissores")
                    )
            except sqlite3.OperationalError:
                pass
            try:
                for r in cm.execute("SELECT ticker, nome FROM ativos WHERE classe='acao'"):
                    tk = (r["ticker"] or "").strip().upper()
                    nome = (r["nome"] or tk).strip()
                    if tk:
                        dic.adicionar(
                            Entidade(
                                id=f"empresa:ext:{_slug(nome or tk)}",
                                nome=nome,
                                tickers=(tk,),
                                cnpj=None,
                                pais="BR",
                                origem="mercado.ativos",
                            )
                        )
            except sqlite3.OperationalError:
                pass

        # 3. terminal.sqlite:nos e nos_apelidos
        if ct is not None:
            try:
                apelidos_por_no: dict[str, list[str]] = defaultdict(list)
                for r in ct.execute("SELECT no, apelido FROM nos_apelidos"):
                    apelidos_por_no[r["no"]].append(r["apelido"])
                for r in ct.execute("SELECT id, nome, pais, emissor, tickers FROM nos WHERE tipo='empresa' AND anonimo=0"):
                    tks = tuple(json.loads(r["tickers"] or "[]"))
                    eid = _entity_id_pesquisa(r["emissor"]) if r["emissor"] else r["id"]
                    dic.adicionar(
                        Entidade(
                            id=eid,
                            nome=r["nome"],
                            tickers=tks,
                            cnpj=None,
                            pais=r["pais"],
                            origem="terminal.nos",
                        ),
                        apelidos=tuple(apelidos_por_no.get(r["id"], [])),
                    )
            except sqlite3.OperationalError:
                pass

        # 4. apelidos.json versionado (funde por ticker/id com os cadastros acima)
        if incluir_apelidos:
            for item in _carregar_apelidos_json():
                dic.adicionar(
                    Entidade(
                        id=item["id"],
                        nome=item["nome"],
                        tickers=tuple(item.get("tickers") or ()),
                        cnpj=item.get("cnpj"),
                        pais=item.get("pais"),
                        origem="apelidos.json",
                    ),
                    apelidos=tuple(item.get("apelidos") or ()),
                )
    finally:
        for conn in fechar:
            conn.close()

    return dic.compilar()


def _estado_entidade(ent: Entidade) -> Literal["resolvida", "nao_listada"]:
    if ent.id.startswith(("empresa:cvm:", "empresa:sec:")) or ent.tickers:
        return "resolvida"
    return "nao_listada"


def _desambiguar_por_contexto(candidatas: list[Entidade], contexto: str) -> Entidade | None:
    if not contexto:
        return None
    ctx_upper = sem_acento(contexto)
    hits: list[Entidade] = []
    for cand in candidatas:
        bate = False
        for tk in cand.tickers:
            if re.search(rf"(?<![A-Z0-9]){re.escape(tk)}(?![A-Z0-9])", ctx_upper):
                bate = True
                break
        if not bate:
            norm_full = normalizar_nome(cand.nome)
            if len(norm_full) >= 6 and re.search(rf"(?<![A-Z0-9]){re.escape(norm_full)}(?![A-Z0-9])", ctx_upper):
                bate = True
        if bate:
            hits.append(cand)
    return hits[0] if len(hits) == 1 else None


def resolver(nome: str, dic: Dicionario, contexto: str = "") -> Resolucao:
    """Resolve um nome citado ou ticker para uma `Entidade`, sem chutar em caso de ambiguidade (ADR 004 §5.7)."""
    bruto = (nome or "").strip()
    if not bruto:
        return Resolucao(estado="desconhecida", entidade=None, candidatas=(), regra="vazio")

    # 1. Ticker B3 explícito (ou ticker presente diretamente no dicionário)
    upper = bruto.upper()
    m_tk = TICKER_RE.fullmatch(upper)
    if m_tk:
        cands = dic.por_ticker(m_tk.group(1))
        if len(cands) == 1:
            return Resolucao(estado=_estado_entidade(cands[0]), entidade=cands[0], candidatas=(cands[0],), regra="ticker_b3")
        if len(cands) > 1:
            escolhida = _desambiguar_por_contexto(cands, contexto)
            if escolhida:
                return Resolucao(estado=_estado_entidade(escolhida), entidade=escolhida, candidatas=tuple(cands), regra="ticker_contexto")
            return Resolucao(estado="ambigua", entidade=None, candidatas=tuple(cands), regra="ticker_ambiguo")

    # Ticker no dicionário (ex.: MSFT, NVDA, MELI) quando escrito em maiúsculas
    if bruto == upper and re.fullmatch(r"[A-Z][A-Z0-9.]{0,5}", upper):
        cands_tk = dic.por_ticker(upper)
        if len(cands_tk) == 1:
            return Resolucao(estado=_estado_entidade(cands_tk[0]), entidade=cands_tk[0], candidatas=(cands_tk[0],), regra="ticker_dic")
        if len(cands_tk) > 1:
            escolhida = _desambiguar_por_contexto(cands_tk, contexto)
            if escolhida:
                return Resolucao(estado=_estado_entidade(escolhida), entidade=escolhida, candidatas=tuple(cands_tk), regra="ticker_contexto")
            return Resolucao(estado="ambigua", entidade=None, candidatas=tuple(cands_tk), regra="ticker_ambiguo")

    # 2. Se o texto citado contém um ticker B3 embutido (ex.: "Localiza (RENT3)")
    tks_no_nome = TICKER_RE.findall(upper)
    if len(tks_no_nome) == 1:
        cands_emb = dic.por_ticker(tks_no_nome[0])
        if len(cands_emb) == 1:
            return Resolucao(
                estado=_estado_entidade(cands_emb[0]),
                entidade=cands_emb[0],
                candidatas=(cands_emb[0],),
                regra="ticker_embutido",
            )

    # 3. Nome normalizado (sem acento e sem sufixos societários)
    norm = normalizar_nome(bruto)
    if norm:
        cands = dic.por_nome(norm)
        if len(cands) == 1:
            ent = cands[0]
            return Resolucao(estado=_estado_entidade(ent), entidade=ent, candidatas=(ent,), regra="nome_exato")
        if len(cands) > 1:
            escolhida = _desambiguar_por_contexto(cands, contexto)
            if escolhida is not None:
                return Resolucao(
                    estado=_estado_entidade(escolhida),
                    entidade=escolhida,
                    candidatas=tuple(cands),
                    regra="nome_contexto",
                )
            return Resolucao(estado="ambigua", entidade=None, candidatas=tuple(cands), regra="nome_ambiguo")

    # 4. Empresa estrangeira ou de capital fechado fora do dicionário (com sinal explícito)
    if norm and len(norm) >= 3 and norm not in STOPWORDS_NOME:
        if _NAO_LISTADA_SUFIXOS_RE.search(bruto) or (contexto and _NAO_LISTADA_CTX_RE.search(contexto)):
            slug = _slug(norm)
            ent_ext = Entidade(
                id=f"empresa:ext:{slug}",
                nome=bruto,
                tickers=(),
                cnpj=None,
                pais=None,
                origem="nao_listada",
            )
            return Resolucao(estado="nao_listada", entidade=ent_ext, candidatas=(ent_ext,), regra="ext_nao_listada")

    return Resolucao(estado="desconhecida", entidade=None, candidatas=(), regra="nao_encontrada")


def _quebrar_paginas_com_offsets(texto: str) -> list[tuple[int | None, int, int]]:
    """Retorna `(pagina, inicio_conteudo, fim_conteudo)` em índices do `texto` original."""
    marcas = list(_PAGINA_RE.finditer(texto))
    if not marcas:
        return [(None, 0, len(texto))]
    out: list[tuple[int | None, int, int]] = []
    for i, m in enumerate(marcas):
        fim = marcas[i + 1].start() if i + 1 < len(marcas) else len(texto)
        out.append((int(m.group(1)), m.end(), fim))
    return out


def _paragrafo_no_offset(texto: str, ini_pag: int, fim_pag: int, pos_abs: int, tam: int, limite: int = 1200) -> str:
    """Extrai o parágrafo literal que contém `[pos_abs, pos_abs + tam]` (sempre substring do texto original)."""
    bloco = texto[ini_pag:fim_pag]
    rel = pos_abs - ini_pag
    # Limites de parágrafo: linha em branco dupla
    antes = bloco.rfind("\n\n", 0, rel)
    p_ini = 0 if antes < 0 else antes + 2
    depois = bloco.find("\n\n", rel + tam)
    p_fim = len(bloco) if depois < 0 else depois
    par = bloco[p_ini:p_fim].strip()
    if len(par) <= limite:
        return par
    # Se o parágrafo excede 1200 chars, recorta janela literal centrada na ocorrência (mantendo substring exata!)
    rel_no_par = max(0, rel - p_ini)
    corte_ini = max(0, rel_no_par - limite // 3)
    corte_fim = min(len(par), corte_ini + limite)
    # Ajusta para não cortar palavras no meio
    if corte_ini > 0:
        esp = par.find(" ", corte_ini, min(corte_ini + 40, corte_fim))
        if esp > 0:
            corte_ini = esp + 1
    if corte_fim < len(par):
        esp = par.rfind(" ", corte_ini, corte_fim)
        if esp > corte_ini + 40:
            corte_fim = esp
    return par[corte_ini:corte_fim].strip()


def mencoes(texto: str, dic: Dicionario) -> list[dict]:
    """Encontra menções a empresas (com ou sem ticker) devolvendo `{nome_citado, inicio, fim, pagina, paragrafo, resolucao}`."""
    if not texto or not texto.strip():
        return []
    if not dic._padroes and dic._por_nome:
        dic.compilar()

    achados: list[dict] = []
    intervalos_usados: list[tuple[int, int]] = []

    def _sobrepoe(a: int, b: int) -> bool:
        return any(not (b <= x or a >= y) for x, y in intervalos_usados)

    for pag, ini_pag, fim_pag in _quebrar_paginas_com_offsets(texto):
        trecho_pag = texto[ini_pag:fim_pag]
        if not trecho_pag.strip():
            continue

        # 1. Tickers B3 explícitos presentes no dicionário
        for m in TICKER_RE.finditer(trecho_pag):
            tk = m.group(1)
            if not dic.por_ticker(tk):
                continue
            abs_ini, abs_fim = ini_pag + m.start(), ini_pag + m.end()
            if _sobrepoe(abs_ini, abs_fim):
                continue
            par = _paragrafo_no_offset(texto, ini_pag, fim_pag, abs_ini, abs_fim - abs_ini)
            res = resolver(tk, dic, contexto=par)
            if res.estado == "desconhecida":
                continue
            pg = pag if pag is not None else pagina_do_trecho(par, texto)
            achados.append(
                {
                    "nome_citado": tk,
                    "inicio": abs_ini,
                    "fim": abs_fim,
                    "pagina": pg,
                    "paragrafo": par,
                    "resolucao": res,
                }
            )
            intervalos_usados.append((abs_ini, abs_fim))

        # 2. Nomes e apelidos no corpo (mapeando offsets de volta para o texto original)
        # Construímos a versão sem acento preservando 1:1 o comprimento de cada caractere base
        chars_norm: list[str] = []
        mapa_idx: list[int] = []
        for idx, ch in enumerate(trecho_pag):
            base = sem_acento(ch)
            if not base:
                continue
            # Converte pontuação em espaço (mantendo só alfanumérico) para casar com normalizar_nome
            for c_norm in base:
                if c_norm.isalnum():
                    chars_norm.append(c_norm)
                else:
                    chars_norm.append(" ")
                mapa_idx.append(idx)
        pag_norm_raw = "".join(chars_norm)
        # Colapsa espaços consecutivos preservando o mapa de índice original
        compact_chars: list[str] = []
        compact_map: list[int] = []
        prev_space = True
        for i, ch in enumerate(pag_norm_raw):
            if ch == " ":
                if not prev_space:
                    compact_chars.append(" ")
                    compact_map.append(mapa_idx[i])
                    prev_space = True
            else:
                compact_chars.append(ch)
                compact_map.append(mapa_idx[i])
                prev_space = False
        pag_norm = "".join(compact_chars)

        for norm, rx, curto in dic._padroes:
            for m in rx.finditer(pag_norm):
                orig_rel_ini = compact_map[m.start()]
                orig_rel_fim = compact_map[m.end() - 1] + 1
                abs_ini, abs_fim = ini_pag + orig_rel_ini, ini_pag + orig_rel_fim
                if _sobrepoe(abs_ini, abs_fim):
                    continue
                literal = trecho_pag[orig_rel_ini:orig_rel_fim]
                # Siglas curtas (<= 3 letras, ex.: WEG, JBS, B3, XP, GPS, PRIO) exigem caixa alta no texto;
                # palavras comuns PT-BR/EN (ex.: vale, visa, rumo, direcional, claro, vibra, meta) exigem inicial maiúscula.
                if curto and literal != literal.upper():
                    continue
                if norm in _PALAVRAS_COMUNS_MAIUSCULA and not any(ch.isupper() for ch in literal):
                    continue
                par = _paragrafo_no_offset(texto, ini_pag, fim_pag, abs_ini, abs_fim - abs_ini)
                res = resolver(literal, dic, contexto=par)
                if res.estado == "desconhecida":
                    continue
                pg = pag if pag is not None else pagina_do_trecho(par, texto)
                achados.append(
                    {
                        "nome_citado": literal,
                        "inicio": abs_ini,
                        "fim": abs_fim,
                        "pagina": pg,
                        "paragrafo": par,
                        "resolucao": res,
                    }
                )
                intervalos_usados.append((abs_ini, abs_fim))

    achados.sort(key=lambda item: (item["inicio"], item["fim"]))
    return achados
