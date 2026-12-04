"""Detecção de tickers e nomes de empresas no corpo de documentos, com mapeamento nome -> ticker/CNPJ.

Carrega o cadastro já existente no projeto (`mercado.sqlite`, `pesquisa.sqlite`, `terminal.sqlite`) em modo
somente leitura, sem depender de LLM nem de chamadas de rede.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from ... import config
from ...radar.base import TICKER_RE, sem_acento

_SUFIXOS_RE = re.compile(
    r"\b(?:S\.?\s*/?\s*A\.?|SOCIEDADE ANONIMA|HOLDINGS?|PARTICIPACOES|PART\.?|EMPREENDIMENTOS|"
    r"COMERCIO|INDUSTRIA|SERVICOS|LTDA\.?|CIA\.?|COMPANHIA|CORP\.?|INC\.?|PLC|NV|"
    r"ON|PN|PNA|PNB|UNT|N1|N2|NM|EJ|ED|EX|BDR)\b"
)
_PONT_RE = re.compile(r"[^A-Z0-9]+")
_PAGINA_RE = re.compile(r"\[página (\d+)\]")

# Palavras genéricas demais para casar sozinhas como nome de empresa sem ticker explícito
STOPWORDS_NOME = frozenset({
    "ACOES", "AGRO", "AGUA", "ALFA", "ALTO", "AMERICAS", "ATIVOS", "BANCO", "BANCOS",
    "BASE", "BENS", "BETA", "BOLSA", "BRASIL", "BRASILEIRA", "CAPITAL", "CASA",
    "CENTRAL", "CENTRO", "CIDADE", "CLASSE", "COMERCIAL", "COMPANHIA", "CONSTRUCAO",
    "CONSUMO", "CONTA", "CREDITO", "DADOS", "DESENVOLVIMENTO", "DIGITAL", "DIREITO",
    "ENERGIA", "ENERGETICA", "ENGENHARIA", "ESTADO", "ESTADOS", "ESTRANGEIRO", "FAZENDA",
    "FINANCEIRA", "FINANCEIRO", "FINANCAS", "FOCO", "FONTE", "FONTES", "FUNDO", "FUNDOS",
    "FUTURO", "GERAL", "GESTAO", "GLOBAL", "GRANDE", "GRUPO", "IMOBILIARIA", "IMOVEIS",
    "INDEX", "INDICE", "INDUSTRIAL", "INFRA", "INTER", "INTERNACIONAL", "INVESTIMENTO",
    "INVESTIMENTOS", "JUROS", "LINHA", "LOCAL", "LOGISTICA", "LONGO", "LUCRO", "MACRO",
    "MAIOR", "MARCA", "MEDIO", "MERCADO", "MINAS", "MOBILE", "MODA", "MULTI", "NACIONAL",
    "NORTE", "NOVA", "NOVO", "OBRAS", "OESTE", "OPERACOES", "OPORTUNIDADE", "OURO",
    "PAGAMENTO", "PAGAMENTOS", "PAIS", "PAPEL", "PARANA", "PARQUE", "PATRIMONIO", "PAULO",
    "PETROLEO", "PLANO", "PODER", "PONTO", "PORTO", "PRAZO", "PRECO", "PREVIDENCIA",
    "PRIME", "PRIVADA", "PRODUCAO", "PRODUTO", "PRODUTOS", "PROJETO", "QUALIDADE",
    "RECEITA", "REDE", "REGIAO", "RENDA", "RESERVA", "RESULTADO", "RETORNO", "RISCO",
    "SANEAMENTO", "SANTA", "SANTO", "SAUDE", "SEGURO", "SEGUROS", "SETOR", "SISTEMA",
    "SISTEMAS", "SOCIAL", "SOLUCOES", "SUL", "TECH", "TECNOLOGIA", "TELECOM", "TEMPO",
    "TERRA", "TESOURO", "TOTAL", "TRANSPORTE", "UNIAO", "UNIDADE", "VALOR", "VAREJO",
    "VERDE", "VIDA", "VISTA",
})


def normalizar_nome(nome: str) -> str:
    """Normaliza nome societário/comercial para busca sem acentos nem sufixos legais."""
    s = sem_acento(nome or "")
    s = _SUFIXOS_RE.sub(" ", s)
    s = _PONT_RE.sub(" ", s)
    s = _SUFIXOS_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


@dataclass(frozen=True)
class EntradaCadastro:
    ticker: str | None
    nome: str
    nome_norm: str
    cnpj: str | None = None
    emissor_id: str | None = None
    origem: str = "cadastro"


@dataclass(frozen=True)
class MencaoEmpresa:
    ticker: str | None
    nome_citado: str
    nome_cadastro: str | None
    cnpj: str | None
    emissor_id: str | None
    origem: str  # 'ticker' | 'nome' | 'titulo'
    paginas: tuple[int, ...]
    ocorrencias: int
    trecho: str = ""


class Cadastro:
    """Índice em memória de tickers e nomes de empresas vindo dos bancos existentes."""

    def __init__(self, entradas: Iterable[EntradaCadastro] = ()):
        self.por_ticker: dict[str, EntradaCadastro] = {}
        self.por_nome: dict[str, list[EntradaCadastro]] = defaultdict(list)
        self._padroes_nome: list[tuple[str, re.Pattern[str], EntradaCadastro]] = []
        for e in entradas:
            self.adicionar(e)
        self._compilar()

    def adicionar(self, e: EntradaCadastro) -> None:
        if e.ticker:
            tk = e.ticker.upper()
            atual = self.por_ticker.get(tk)
            if atual is None or (not atual.cnpj and e.cnpj) or (not atual.emissor_id and e.emissor_id):
                self.por_ticker[tk] = EntradaCadastro(
                    ticker=tk,
                    nome=e.nome or (atual.nome if atual else tk),
                    nome_norm=e.nome_norm or normalizar_nome(e.nome),
                    cnpj=e.cnpj or (atual.cnpj if atual else None),
                    emissor_id=e.emissor_id or (atual.emissor_id if atual else None),
                    origem=e.origem,
                )
        norm = e.nome_norm or normalizar_nome(e.nome)
        if norm and len(norm) >= 3 and norm not in STOPWORDS_NOME:
            lista = self.por_nome[norm]
            if not any(x.ticker == e.ticker and x.cnpj == e.cnpj and x.emissor_id == e.emissor_id for x in lista):
                lista.append(
                    EntradaCadastro(
                        ticker=e.ticker.upper() if e.ticker else None,
                        nome=e.nome,
                        nome_norm=norm,
                        cnpj=e.cnpj,
                        emissor_id=e.emissor_id,
                        origem=e.origem,
                    )
                )

    def _compilar(self) -> None:
        self._padroes_nome = []
        # Nomes únicos (sem ambiguidade entre CNPJs diferentes) entram na busca automática de corpo
        itens = sorted(self.por_nome.items(), key=lambda kv: -len(kv[0]))
        for norm, candidatos in itens:
            cnpjs = {c.cnpj for c in candidatos if c.cnpj}
            emissores = {c.emissor_id for c in candidatos if c.emissor_id}
            if len(cnpjs) > 1 or len(emissores) > 1:
                continue
            # Prefere candidato que tem ticker, CNPJ e emissor_id, enriquecendo a partir de por_ticker
            escolhido = sorted(
                candidatos,
                key=lambda c: (c.ticker is None, c.cnpj is None, c.emissor_id is None, c.ticker or ""),
            )[0]
            if escolhido.ticker and escolhido.ticker in self.por_ticker:
                ref = self.por_ticker[escolhido.ticker]
                escolhido = EntradaCadastro(
                    ticker=escolhido.ticker,
                    nome=escolhido.nome or ref.nome,
                    nome_norm=norm,
                    cnpj=escolhido.cnpj or ref.cnpj,
                    emissor_id=escolhido.emissor_id or ref.emissor_id,
                    origem=escolhido.origem,
                )
            rx = re.compile(rf"(?<![A-Z0-9]){re.escape(norm)}(?![A-Z0-9])")
            self._padroes_nome.append((norm, rx, escolhido))

    @property
    def tickers_validos(self) -> set[str] | None:
        return set(self.por_ticker) if self.por_ticker else None


def _ro(p: Path) -> sqlite3.Connection | None:
    if not p.exists():
        return None
    try:
        c = sqlite3.connect(f"file:{p.resolve()}?mode=ro", uri=True, timeout=10)
    except sqlite3.OperationalError:
        return None
    c.row_factory = sqlite3.Row
    return c


def carregar_cadastro(
    *,
    mercado: sqlite3.Connection | None = None,
    pesquisa: sqlite3.Connection | None = None,
    terminal: sqlite3.Connection | None = None,
    home: Path | None = None,
) -> Cadastro:
    """Lê cadastros existentes (`mercado.sqlite`, `pesquisa.sqlite`, `terminal.sqlite`) em modo somente leitura."""
    base = home or config.home()
    fechar: list[sqlite3.Connection] = []
    if mercado is None:
        mercado = _ro(base / "mercado.sqlite")
        if mercado is not None:
            fechar.append(mercado)
    if pesquisa is None:
        pesquisa = _ro(base / "pesquisa" / "pesquisa.sqlite")
        if pesquisa is not None:
            fechar.append(pesquisa)
    if terminal is None:
        terminal = _ro(base / "terminal" / "terminal.sqlite")
        if terminal is not None:
            fechar.append(terminal)

    entradas: list[EntradaCadastro] = []
    try:
        if pesquisa is not None:
            try:
                for r in pesquisa.execute("SELECT id, nome, cnpj, tickers FROM emissores"):
                    tks = json.loads(r["tickers"] or "[]")
                    tk0 = tks[0] if tks else None
                    nome = r["nome"] or ""
                    norm = normalizar_nome(nome)
                    if tks:
                        for tk in tks:
                            entradas.append(EntradaCadastro(tk, nome, norm, r["cnpj"], r["id"], "pesquisa"))
                    elif norm:
                        entradas.append(EntradaCadastro(tk0, nome, norm, r["cnpj"], r["id"], "pesquisa"))
            except sqlite3.OperationalError:
                pass

        if mercado is not None:
            try:
                for r in mercado.execute("SELECT ticker, cnpj, nome FROM emissores"):
                    nome = r["nome"] or r["ticker"]
                    entradas.append(EntradaCadastro(r["ticker"], nome, normalizar_nome(nome), r["cnpj"], None, "mercado.emissores"))
            except sqlite3.OperationalError:
                pass
            try:
                for r in mercado.execute("SELECT ticker, nome FROM ativos WHERE classe='acao'"):
                    nome = r["nome"] or r["ticker"]
                    entradas.append(EntradaCadastro(r["ticker"], nome, normalizar_nome(nome), None, None, "mercado.ativos"))
            except sqlite3.OperationalError:
                pass

        if terminal is not None:
            try:
                for r in terminal.execute("SELECT id, nome, emissor, tickers FROM nos WHERE tipo='empresa'"):
                    tks = json.loads(r["tickers"] or "[]")
                    tk0 = tks[0] if tks else None
                    nome = r["nome"] or ""
                    entradas.append(EntradaCadastro(tk0, nome, normalizar_nome(nome), None, r["emissor"] or r["id"], "terminal.nos"))
                for r in terminal.execute(
                    "SELECT a.apelido, n.nome, n.emissor, n.tickers, n.id FROM nos_apelidos a JOIN nos n ON n.id = a.no WHERE n.tipo='empresa'"
                ):
                    tks = json.loads(r["tickers"] or "[]")
                    tk0 = tks[0] if tks else None
                    entradas.append(
                        EntradaCadastro(tk0, r["apelido"], normalizar_nome(r["apelido"]), None, r["emissor"] or r["id"], "terminal.apelidos")
                    )
            except sqlite3.OperationalError:
                pass
    finally:
        for c in fechar:
            c.close()

    return Cadastro(entradas)


def _quebrar_paginas(texto: str) -> list[tuple[int | None, str]]:
    marcas = list(_PAGINA_RE.finditer(texto))
    if not marcas:
        return [(None, texto)]
    out: list[tuple[int | None, str]] = []
    for i, m in enumerate(marcas):
        fim = marcas[i + 1].start() if i + 1 < len(marcas) else len(texto)
        out.append((int(m.group(1)), texto[m.end() : fim]))
    return out


def _recorte(texto: str, pos: int, tam: int, folga: int = 80) -> str:
    ini = max(0, pos - folga)
    fim = min(len(texto), pos + tam + folga)
    return re.sub(r"\s+", " ", texto[ini:fim]).strip()[:240]


def detectar(
    texto: str,
    cadastro: Cadastro | None = None,
    *,
    titulo: str = "",
) -> list[MencaoEmpresa]:
    """Detecta tickers e nomes de empresas no corpo (e título) com página e mapeamento para CNPJ/ticker."""
    cad = cadastro or Cadastro()
    validos = cad.tickers_validos
    blocos: list[tuple[int | None, str, bool]] = []
    if titulo:
        blocos.append((None, titulo, True))
    if texto:
        for pg, corpo in _quebrar_paginas(texto):
            blocos.append((pg, corpo, False))

    acum: dict[str, dict] = {}

    def _chave(ent: EntradaCadastro | None, tk: str | None, nome_norm: str) -> str:
        if ent and ent.cnpj:
            return f"cnpj:{ent.cnpj}"
        if ent and ent.emissor_id:
            return f"emissor:{ent.emissor_id}"
        if tk:
            return f"ticker:{tk}"
        return f"nome:{nome_norm}"

    def _registrar(
        chave: str,
        *,
        ticker: str | None,
        nome_citado: str,
        nome_cadastro: str | None,
        cnpj: str | None,
        emissor_id: str | None,
        origem: str,
        pagina: int | None,
        trecho: str,
    ) -> None:
        item = acum.get(chave)
        if item is None:
            acum[chave] = {
                "ticker": ticker,
                "nome_citado": nome_citado,
                "nome_cadastro": nome_cadastro,
                "cnpj": cnpj,
                "emissor_id": emissor_id,
                "origem": origem,
                "paginas": {pagina} if pagina is not None else set(),
                "ocorrencias": 1,
                "trecho": trecho,
            }
            return
        item["ocorrencias"] += 1
        if pagina is not None:
            item["paginas"].add(pagina)
        if not item["ticker"] and ticker:
            item["ticker"] = ticker
        if not item["cnpj"] and cnpj:
            item["cnpj"] = cnpj
        if not item["emissor_id"] and emissor_id:
            item["emissor_id"] = emissor_id
        # Prefere origem de corpo ('ticker' ou 'nome') sobre 'titulo'
        if item["origem"] == "titulo" and origem != "titulo":
            item["origem"] = origem
            if trecho:
                item["trecho"] = trecho

    for pg, bloco, eh_titulo in blocos:
        if not bloco or not bloco.strip():
            continue
        # 1. Tickers explícitos
        for m in TICKER_RE.finditer(bloco):
            tk = m.group(1)
            if validos is not None and tk not in validos:
                continue
            ent = cad.por_ticker.get(tk)
            _registrar(
                _chave(ent, tk, tk),
                ticker=tk,
                nome_citado=tk,
                nome_cadastro=ent.nome if ent else None,
                cnpj=ent.cnpj if ent else None,
                emissor_id=ent.emissor_id if ent else None,
                origem="titulo" if eh_titulo else "ticker",
                pagina=pg,
                trecho=_recorte(bloco, m.start(), len(tk)),
            )

        # 2. Nomes de empresas do cadastro (normalizados)
        if cad._padroes_nome:
            bloco_norm = sem_acento(bloco)
            bloco_norm = _PONT_RE.sub(" ", bloco_norm)
            bloco_norm = re.sub(r"\s+", " ", bloco_norm)
            for norm, rx, ent in cad._padroes_nome:
                # Nomes curtos (3 letras, ex.: WEG, JBS, CSN) exigem sigla em maiúsculas no texto original
                if len(norm) == 3:
                    for m in re.finditer(rf"(?<![A-Za-z0-9]){re.escape(norm)}(?![A-Za-z0-9])", bloco):
                        _registrar(
                            _chave(ent, ent.ticker, norm),
                            ticker=ent.ticker,
                            nome_citado=ent.nome,
                            nome_cadastro=ent.nome,
                            cnpj=ent.cnpj,
                            emissor_id=ent.emissor_id,
                            origem="titulo" if eh_titulo else "nome",
                            pagina=pg,
                            trecho=_recorte(bloco, m.start(), len(norm)),
                        )
                    continue
                for m in rx.finditer(bloco_norm):
                    _registrar(
                        _chave(ent, ent.ticker, norm),
                        ticker=ent.ticker,
                        nome_citado=ent.nome,
                        nome_cadastro=ent.nome,
                        cnpj=ent.cnpj,
                        emissor_id=ent.emissor_id,
                        origem="titulo" if eh_titulo else "nome",
                        pagina=pg,
                        trecho=_recorte(bloco_norm, m.start(), len(norm)),
                    )

    out = [
        MencaoEmpresa(
            ticker=v["ticker"],
            nome_citado=v["nome_citado"],
            nome_cadastro=v["nome_cadastro"],
            cnpj=v["cnpj"],
            emissor_id=v["emissor_id"],
            origem=v["origem"],
            paginas=tuple(sorted(v["paginas"])),
            ocorrencias=v["ocorrencias"],
            trecho=v["trecho"],
        )
        for v in acum.values()
    ]
    out.sort(key=lambda m: (-m.ocorrencias, m.ticker or "", m.nome_citado))
    return out
