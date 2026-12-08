"""Dossiê de empresa: fatos -> métricas -> custo de capital -> DCF, DCF reverso, taxa-base -> pacote congelado.

Toda premissa numérica tem `origem`, `unidade`, `fonte` e `data`: um fato (id), uma série (artefato) ou uma
regra declarada aqui. Regras de premissa são mecânicas (mesma base de dados, mesmo dossiê) para que o debate
entre modelos discuta a história e os números, não a aritmética. O hash do pacote prova que proponente e
cético leram exatamente o mesmo material, e `reproduzir` refaz o cálculo só a partir das entradas congeladas.

Qualquer emissor BR (`cvm:<cd>`) ou EUA (`sec:<cik10>`) pode ser resolvido pelo cadastro
(`resolver_empresa`); os `PILOTOS` continuam como cadastro curado. Bancos, seguradoras, holdings
financeiras, FIIs, REITs e ETFs recebem diagnóstico de não aplicabilidade em vez de FCFF genérico.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import tempfile
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from statistics import mean

from .. import config
from . import fatos as F
from . import mercado as M
from . import sec as S
from . import taxa_base as TB
from .valuation import Entradas, beta_realavancado, cagr, dcf, reverso, sensibilidade, wacc

VERSAO_METODO = "pesquisa-0.3.0"


@dataclass(frozen=True)
class Empresa:
    ticker: str
    emissor: str
    nome: str
    pais_damodaran: str
    moeda: str
    industria_damodaran: str
    fonte_preco: str  # "b3", "registrado" (series já gravadas) ou "yahoo" (só com autorização expressa)
    porte_minimo_taxa_base: float  # receita mínima no início da janela para a taxa-base
    fracao_receita_pais: float = 1.0  # exposição ao risco-país (λ de Damodaran)
    fonte_fracao_receita: str = "premissa conservadora: 100% exposto ao risco-país (receita por geografia não ingerida)"
    pais: str = ""  # "BR" ou "US"; vazio = deduzido do emissor
    setor_fonte: str | None = None  # setor declarado (CVM/mercado) ou "SIC nnnn descrição"
    classe: str | None = None  # classe do ativo na B3 (acao, fii, etf)
    sic: str | None = None
    aplicavel: bool = True
    motivo_nao_aplicavel: str | None = None
    ressalva_setor: str | None = None
    origem_cadastro: str = "PILOTOS"
    lacunas_cadastro: tuple[str, ...] = ()


PILOTOS = {
    "WEGE3": Empresa("WEGE3", "cvm:5410", "WEG S.A.", "Brazil", "BRL", "Electrical Equipment", "b3", 10e9, pais="BR"),
    "MSFT": Empresa("MSFT", "sec:0000789019", "Microsoft Corp.", "United States", "USD",
                    "Software (System & Application)", "yahoo", 50e9, pais="US"),
    # As cinco empresas das teses (radar e oficina). Códigos CVM conferidos no universo do terminal.
    "UGPA3": Empresa("UGPA3", "cvm:18465", "Ultrapar Participações S.A.", "Brazil", "BRL", "Oil/Gas Distribution", "b3", 30e9,
                     pais="BR", ressalva_setor="concessão regulada: valor depende de tarifa/RAB e prazo da concessão, não de crescimento livre"),
    "CPLE3": Empresa("CPLE3", "cvm:14311", "Copel", "Brazil", "BRL", "Power", "b3", 10e9, pais="BR",
                     ressalva_setor="concessão regulada: valor depende de tarifa/RAB e prazo da concessão, não de crescimento livre"),
    "ALOS3": Empresa("ALOS3", "cvm:22357", "Allos S.A.", "Brazil", "BRL", "Real Estate (Operations & Services)", "b3", 1e9, pais="BR"),
    "SMFT3": Empresa("SMFT3", "cvm:24260", "Smartfit Escola de Ginástica e Dança S.A.", "Brazil", "BRL", "Recreation", "b3", 1e9, pais="BR"),
    "VULC3": Empresa("VULC3", "cvm:11762", "Vulcabras S.A.", "Brazil", "BRL", "Shoe", "b3", 1e9, pais="BR"),
}


class EmpresaNaoEncontrada(LookupError):
    """Nenhum cadastro local reconhece o identificador."""


class EmpresaAmbigua(LookupError):
    """O identificador aponta para mais de um emissor; o chamador escolhe pelo id."""

    def __init__(self, identificador: str, candidatos: list[str]):
        self.candidatos = sorted(candidatos)
        super().__init__(f"{identificador} é ambíguo: {', '.join(self.candidatos)}; use o id do emissor")


class InsumosInsuficientes(ValueError):
    """Falta insumo mínimo (receita TTM, EBIT TTM, ações, preço, balanço): não há DCF honesto."""

    def __init__(self, faltando: list[str], lacunas: list[str] | None = None):
        self.faltando = list(faltando)
        self.lacunas = list(lacunas or [])
        super().__init__("insumos mínimos ausentes: " + ", ".join(self.faltando))


class MoedaIncompativel(ValueError):
    """Fato ou preço em moeda diferente da moeda do emissor (sem conversão silenciosa)."""


# ------------------------------------------------------------------ setor -> indústria e aplicabilidade
# Setor (classificação do mercado.sqlite) -> indústria Damodaran para o β desalavancado e o ROC setorial.
INDUSTRIA_BR = {
    "Energia Elétrica": "Power",
    "Construção Civil": "Homebuilding",
    "Petróleo, Gás e Biocombustíveis": "Oil/Gas (Integrated)",
    "Comércio e Distribuição": "Retail (Distributors)",
    "Comércio": "Retail (General)",
    "Transporte": "Transportation",
    "Serv.Méd.Hospit. Análises e Diagnósticos": "Hospitals/Healthcare Facilities",
    "Material de Transporte": "Auto Parts",
    "Madeira e Papel": "Paper/Forest Products",
    "Água e Saneamento": "Utility (Water)",
    "Siderurgia e Metalurgia": "Steel",
    "Exploração de Imóveis": "Real Estate (Operations & Services)",
    "Alimentos Processados": "Food Processing",
    "Telecomunicações": "Telecom. Services",
    "Tecidos, Vestuário e Calçados": "Apparel",
    "Máquinas e Equipamentos": "Machinery",
    "Mineração": "Metals & Mining",
    "Programas e Serviços": "Software (System & Application)",
    "Agropecuária": "Farming/Agriculture",
    "Serviços Diversos": "Business & Consumer Services",
    "Químicos": "Chemical (Diversified)",
    "Construção e Engenharia": "Engineering/Construction",
    "Computadores e Equipamentos": "Computers/Peripherals",
    "Automóveis e Motocicletas": "Auto & Truck",
    "Viagens e Lazer": "Hotel/Gaming",
    "Produtos de Uso Pessoal e de Limpeza": "Household Products",
    "Gás": "Oil/Gas Distribution",
    "Bebidas": "Beverage (Alcoholic)",
    "Diversos": "Diversified",
}
# Financeiras e holdings pedem outro método (valor por patrimônio/lucro distribuível, não FCFF).
FORA_BR = {"Intermediários Financeiros", "Previdência e Seguros", "Serviços Financeiros Diversos", "Holdings Diversificadas"}
PADRAO = "Total Market (without financials)"
RESSALVA_COMMODITY = "commodity: receita e margem seguem o preço da commodity; CAGR histórico não é tendência"
RESSALVA_REGULADA = "concessão regulada: valor depende de tarifa/RAB e prazo da concessão, não de crescimento livre"
# Onde o FCFF genérico engana: o leitor precisa ver o aviso ao lado do número.
RESSALVA_BR = {
    **{k: RESSALVA_COMMODITY for k in ("Petróleo, Gás e Biocombustíveis", "Mineração", "Siderurgia e Metalurgia",
                                       "Madeira e Papel", "Agropecuária", "Químicos")},
    **{k: RESSALVA_REGULADA for k in ("Energia Elétrica", "Água e Saneamento", "Gás")},
}
# Palavras do setor declarado à CVM (SETOR_ATIV) que denunciam financeira/holding (mesma regra da taxa-base).
_FIN_BR = re.compile(r"banc|intermedia|segur|previd|arrendamento mercantil|securitiz|cr[eé]dito|holding|"
                     r"fundo de investimento|fii\b|imobili[aá]rio \(fii\)", re.I)
_COMMODITY_BR = re.compile(r"petr[oó]leo|minera|siderur|metalur|papel e celulose|agricultura|agropecu|qu[ií]mic", re.I)
_REGULADA_BR = re.compile(r"energia el[eé]trica|saneamento|[aá]gua|g[aá]s\b|concess", re.I)
_FUNDO = re.compile(r"\bfii\b|fundo de investimento imobili|\betf\b|exchange[- ]traded|[ií]ndice.*fundo|"
                    r"real estate investment trust|\breit\b", re.I)
_FIN_US = re.compile(r"\bbank|bancorp|savings institution|insurance|\breit\b|real estate investment trust|"
                     r"investment trust|security brokers|finance services|credit institution|"
                     r"holding offices|\bfinance\b", re.I)

# Faixas SIC -> indústria Damodaran (primeira que casar vence: as específicas vêm antes).
INDUSTRIA_US: list[tuple[int, int, str]] = [
    (7370, 7379, "Software (System & Application)"),
    (3570, 3579, "Computers/Peripherals"),
    (3670, 3679, "Semiconductor"),
    (3661, 3669, "Telecom. Equipment"),
    (2830, 2836, "Drugs (Pharmaceutical)"),
    (3840, 3851, "Healthcare Products"),
    (2080, 2085, "Beverage (Alcoholic)"),
    (2086, 2087, "Beverage (Soft)"),
    (2000, 2099, "Food Processing"),
    (2911, 2911, "Oil/Gas (Integrated)"),
    (1300, 1389, "Oil/Gas (Production and Exploration)"),
    (1000, 1499, "Metals & Mining"),
    (3310, 3399, "Steel"),
    (2800, 2899, "Chemical (Diversified)"),
    (3714, 3714, "Auto Parts"),
    (3711, 3716, "Auto & Truck"),
    (3720, 3729, "Aerospace/Defense"),
    (3500, 3569, "Machinery"),
    (3600, 3699, "Electrical Equipment"),
    (4940, 4949, "Utility (Water)"),
    (4920, 4929, "Oil/Gas Distribution"),
    (4900, 4999, "Power"),
    (4800, 4899, "Telecom. Services"),
    (4000, 4799, "Transportation"),
    (5200, 5999, "Retail (General)"),
    (5000, 5199, "Retail (Distributors)"),
    (8000, 8099, "Hospitals/Healthcare Facilities"),
    (7000, 7099, "Hotel/Gaming"),
    (7300, 7399, "Business & Consumer Services"),
    (6500, 6599, "Real Estate (Operations & Services)"),
    (1500, 1799, "Engineering/Construction"),
    (100, 999, "Farming/Agriculture"),
]
_SIC_COMMODITY = [(100, 999), (1000, 1499), (2911, 2911), (3310, 3399), (2800, 2899), (2400, 2499), (2600, 2699)]
_SIC_REGULADA = [(4900, 4999)]


def _sic_num(*textos: str | None) -> int | None:
    for t in textos:
        m = re.search(r"\b(\d{3,4})\b", t or "")
        if m and int(m.group(1)) > 0:
            return int(m.group(1))
    return None


def _na_faixa(n: int | None, faixas) -> bool:
    return n is not None and any(a <= n <= b for a, b in faixas)


def industria_us(sic: int | str | None) -> str | None:
    n = sic if isinstance(sic, int) else _sic_num(sic)
    return next((nome for a, b, nome in INDUSTRIA_US if n is not None and a <= n <= b), None)


def verificar_aplicabilidade(pais: str, *, setor: str | None = None, classe: str | None = None, sic: str | int | None = None,
                             setor_fonte: str | None = None) -> tuple[bool, str | None, str | None]:
    """(aplicavel, motivo_nao_aplicavel, ressalva_setor) do FCFF genérico para o emissor.

    FCFF trata dívida como financiamento; em banco, seguradora, previdência e holding financeira ela é
    matéria-prima, e FII/REIT/ETF distribuem resultado de carteira. Para esses, o dossiê devolve diagnóstico.
    """
    pais = (pais or "").upper()
    texto = " ".join(x for x in (setor, setor_fonte) if x)
    cl = (classe or "").strip().lower()
    if cl in ("fii", "etf"):
        tipo = "FII" if cl == "fii" else "ETF"
        return False, f"{tipo}: fundo distribui resultado de carteira; FCFF genérico não se aplica", None
    if _FUNDO.search(texto):
        return False, f"fundo/REIT/ETF ({texto.strip()}): FCFF genérico não se aplica", None
    if pais == "BR":
        if (setor or "") in FORA_BR or _FIN_BR.search(texto):
            return False, (f"financeira/holding ({texto.strip()}): dívida é matéria-prima, valor por patrimônio "
                           "ou lucro distribuível; FCFF genérico não se aplica"), None
        ressalva = RESSALVA_BR.get(setor or "")
        if ressalva is None and texto:
            ressalva = (RESSALVA_REGULADA if _REGULADA_BR.search(texto)
                        else RESSALVA_COMMODITY if _COMMODITY_BR.search(texto) else None)
        return True, None, ressalva
    n = sic if isinstance(sic, int) else _sic_num(str(sic) if sic is not None else None, setor_fonte)
    if n == 6798:
        return False, "REIT (SIC 6798): distribui resultado imobiliário; FCFF genérico não se aplica", None
    if _na_faixa(n, [(6000, 6499), (6700, 6799)]) or _FIN_US.search(texto):
        return False, (f"financeira ({texto.strip() or f'SIC {n}'}): dívida é matéria-prima; "
                       "FCFF genérico não se aplica"), None
    ressalva = (RESSALVA_REGULADA if _na_faixa(n, _SIC_REGULADA)
                else RESSALVA_COMMODITY if _na_faixa(n, _SIC_COMMODITY) else None)
    return True, None, ressalva


# ------------------------------------------------------------------ resolução por cadastro
@contextmanager
def _ro(caminho: Path | None):
    """Conexão somente leitura (mode=ro) ou None se o arquivo não existe; nunca cria o banco."""
    if caminho is None or not Path(caminho).is_file():
        yield None
        return
    con = sqlite3.connect(Path(caminho).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        con.row_factory = sqlite3.Row
        yield con
    finally:
        con.close()


def _consulta(con: sqlite3.Connection | None, sql: str, args: tuple) -> list[sqlite3.Row]:
    if con is None:
        return []
    try:
        return con.execute(sql, args).fetchall()
    except sqlite3.Error:  # tabela ausente/esquema antigo: fonte indisponível, não erro fatal
        return []


def _cadastro_cvm_em_cache(c: sqlite3.Connection) -> dict[str, dict]:
    """Cadastro CVM só se já coletado (nunca vai à rede daqui)."""
    from . import artefatos, cvm
    row = c.execute("SELECT sha256 FROM artefatos WHERE url=? AND caminho<>'' ORDER BY coletado_em DESC LIMIT 1",
                    (cvm.CADASTRO,)).fetchone()
    if not row:
        return {}
    try:
        bruto = artefatos.ler(c, row[0])
    except (OSError, KeyError, ValueError):
        return {}
    out = {}
    for r in csv.DictReader(io.StringIO(bruto.decode("latin-1")), delimiter=";"):
        cd = (r.get("CD_CVM") or "").lstrip("0")
        if cd:
            out[cd] = {"nome": r.get("DENOM_SOCIAL"), "cnpj": r.get("CNPJ_CIA"), "setor": r.get("SETOR_ATIV"),
                       "situacao": r.get("SIT"), "sha": row[0]}
    return out


def _so_digitos(s: str | None) -> str:
    return "".join(ch for ch in (s or "") if ch.isdigit())


def _normalizar_emissor(ident: str) -> str:
    pref, _, cod = ident.strip().partition(":")
    pref = pref.lower()
    if pref == "sec":
        return f"sec:{S.validar_cik(cod)}"
    if pref == "cvm":
        dig = cod.strip()
        if not dig.isascii() or not dig.isdigit() or int(dig) <= 0:
            raise ValueError("código CVM inválido")
        return f"cvm:{dig.lstrip('0')}"
    return ident.strip()


def _tickers_json(s: str | None) -> list[str]:
    try:
        v = json.loads(s or "[]")
    except ValueError:
        return []
    return [str(x).upper() for x in v] if isinstance(v, list) else []


def _porte(pais: str, receita: float | None) -> float:
    if pais == "BR":
        return min(10e9, max(5e8, 0.3 * (receita or 0)))
    return min(50e9, max(1e9, 0.3 * (receita or 0)))


def _fmt_porte_tb(valor: float, simbolo: str) -> str:
    if valor >= 1e9:
        bi = valor / 1e9
        return f"{simbolo} {bi:.0f} bi" if abs(bi - round(bi)) < 1e-6 else f"{simbolo} {bi:.1f} bi"
    return f"{simbolo} {valor / 1e6:.0f} mi"


def resolver_empresa(c: sqlite3.Connection, identificador: str, *, mercado_sqlite: Path | None = None,
                     terminal_sqlite: Path | None = None, em: date | None = None) -> Empresa:
    """Empresa (identidade, país, moeda, indústria, fonte de preço e aplicabilidade) a partir do cadastro local.

    Fontes, todas locais e somente leitura: `emissores` da pesquisa, `ativos`/`emissores` do mercado.sqlite,
    `universo` do terminal e o cadastro CVM já em cache. `PILOTOS` entram como curadoria (indústria e porte
    revisados) quando o emissor coincide, e como último recurso quando nenhum cadastro conhece o código.
    """
    ident = (identificador or "").strip()
    if not ident:
        raise EmpresaNaoEncontrada("identificador vazio")
    home = config.home(criar=False)
    mercado_sqlite = mercado_sqlite if mercado_sqlite is not None else home / "mercado.sqlite"
    terminal_sqlite = terminal_sqlite if terminal_sqlite is not None else home / "terminal" / "terminal.sqlite"
    por_id = ident.lower().startswith(("cvm:", "sec:"))
    emissor_pedido = _normalizar_emissor(ident) if por_id else None
    ticker = None if por_id else ident.upper()

    fontes: list[str] = []
    candidatos: dict[str, dict] = {}

    def junta(eid: str, fonte: str, **campos):
        d = candidatos.setdefault(eid, {})
        for k, v in campos.items():
            if v not in (None, "") and d.get(k) in (None, ""):
                d[k] = v
        if fonte not in fontes:
            fontes.append(fonte)

    # 1) pesquisa.sqlite: emissores (gravados pela ingestão CVM/SEC)
    if por_id:
        rows = c.execute("SELECT * FROM emissores WHERE id=?", (emissor_pedido,)).fetchall()
    else:
        rows = [r for r in c.execute("SELECT * FROM emissores WHERE tickers LIKE ?", (f'%"{ticker}"%',)).fetchall()
                if ticker in _tickers_json(r["tickers"])]
    for r in rows:
        tks = _tickers_json(r["tickers"])
        junta(r["id"], "pesquisa.emissores", nome=r["nome"], moeda=r["moeda"], cnpj=r["cnpj"],
              setor_fonte=r["setor_fonte"], ticker=ticker or (tks[0] if tks else None))

    # 2) terminal.sqlite: universo (BR e EUA)
    with _ro(terminal_sqlite) as t:
        if por_id:
            rows = _consulta(t, "SELECT * FROM universo WHERE id=?", (emissor_pedido,))
        else:
            rows = [r for r in _consulta(t, "SELECT * FROM universo WHERE ticker=? OR tickers LIKE ?",
                                         (ticker, f'%"{ticker}"%'))
                    if r["ticker"].upper() == ticker or ticker in _tickers_json(r["tickers"])]
        for r in rows:
            junta(r["id"], "terminal.universo", nome=r["nome"], moeda=r["moeda"], setor=r["setor"],
                  setor_fonte=r["setor_fonte"], sic=r["sic"], receita=r["receita"], ticker=ticker or r["ticker"])

    # 3) mercado.sqlite (B3): classe, setor e CNPJ -> código CVM pelo cadastro em cache
    cad = _cadastro_cvm_em_cache(c)
    ativo = None
    if ticker:
        with _ro(mercado_sqlite) as m:
            a = _consulta(m, "SELECT * FROM ativos WHERE ticker=?", (ticker,))
            e = _consulta(m, "SELECT * FROM emissores WHERE ticker=?", (ticker,))
        ativo = dict(a[0]) if a else None
        if ativo or e:
            fontes.append("mercado.sqlite")
        cnpj = _so_digitos(e[0]["cnpj"]) if e else ""
        if cnpj:
            for cd, d in cad.items():
                if _so_digitos(d.get("cnpj")) == cnpj:
                    junta(f"cvm:{cd}", "cvm.cadastro", nome=d.get("nome"), cnpj=d.get("cnpj"), ticker=ticker)
        if ativo:
            for eid, d in candidatos.items():
                if eid.startswith(("cvm:", "b3:")):
                    d.setdefault("classe", ativo.get("classe"))
                    d.setdefault("setor_mercado", ativo.get("setor"))
    # 4) cadastro CVM (setor declarado) para os candidatos cvm
    for eid, d in candidatos.items():
        if eid.startswith("cvm:") and eid[4:] in cad:
            x = cad[eid[4:]]
            d.setdefault("setor_cvm", x.get("setor"))
            d.setdefault("nome", x.get("nome"))
            if "cvm.cadastro" not in fontes:
                fontes.append("cvm.cadastro")
    if por_id and emissor_pedido.startswith("cvm:") and emissor_pedido not in candidatos and emissor_pedido[4:] in cad:
        x = cad[emissor_pedido[4:]]
        junta(emissor_pedido, "cvm.cadastro", nome=x.get("nome"), cnpj=x.get("cnpj"), setor_cvm=x.get("setor"))

    piloto = None
    if ticker and ticker in PILOTOS:
        piloto = PILOTOS[ticker]
    elif emissor_pedido:
        piloto = next((p for p in PILOTOS.values() if p.emissor == emissor_pedido), None)

    # FII/ETF da B3 sem emissor CVM de companhia aberta: identidade é o próprio ticker
    if not candidatos and ativo and (ativo.get("classe") or "") in ("fii", "etf"):
        candidatos[f"b3:{ticker}"] = {"nome": ativo.get("nome"), "classe": ativo.get("classe"),
                                      "setor_mercado": ativo.get("setor"), "ticker": ticker}
    if not candidatos:
        if piloto:
            return _completar(piloto, origem="PILOTOS (sem cadastro local)")
        raise EmpresaNaoEncontrada(f"{ident}: nenhum cadastro local (pesquisa, mercado, terminal, CVM) conhece o código")
    if len(candidatos) > 1:
        if piloto and piloto.emissor in candidatos:
            candidatos = {piloto.emissor: candidatos[piloto.emissor]}
        else:
            raise EmpresaAmbigua(ident, list(candidatos))

    eid, d = next(iter(candidatos.items()))
    pais = "BR" if eid.startswith(("cvm:", "b3:")) else "US"
    moeda_esperada = "BRL" if pais == "BR" else "USD"
    lac: list[str] = []
    moeda = d.get("moeda") or moeda_esperada
    if moeda != moeda_esperada:
        lac.append(f"cadastro declara moeda {moeda} para {eid}; esperado {moeda_esperada} (fatos em outra moeda são recusados)")
    setor_mercado = d.get("setor_mercado")
    setor_fonte = d.get("setor_cvm") or d.get("setor_fonte")
    sic = d.get("sic") or (str(_sic_num(d.get("setor_fonte"))) if pais == "US" and _sic_num(d.get("setor_fonte")) else None)
    aplic, motivo, ressalva = verificar_aplicabilidade(pais, setor=setor_mercado, classe=d.get("classe"), sic=sic,
                                                       setor_fonte=setor_fonte)
    if pais == "BR":
        industria = INDUSTRIA_BR.get(setor_mercado or "")
    else:
        industria = industria_us(sic)
    if industria is None:
        industria = PADRAO
        if aplic:
            lac.append(f"indústria Damodaran sem mapeamento para setor '{setor_mercado or setor_fonte or sic or 'n/d'}': "
                       f"usado '{PADRAO}' (β e ROC de mercado amplo, não do setor)")
    tk = d.get("ticker") or ticker or eid.split(":", 1)[1]
    receita = d.get("receita")
    if receita is None and eid.startswith(("cvm:", "sec:")):
        an = F.anuais(c, eid, "receita", em or date.today())
        receita = an[-1].valor if an else None
    emp = Empresa(
        tk, eid, d.get("nome") or tk, "Brazil" if pais == "BR" else "United States", moeda_esperada, industria,
        "b3" if pais == "BR" else "registrado", _porte(pais, receita), pais=pais, setor_fonte=setor_fonte or setor_mercado,
        classe=d.get("classe"), sic=sic, aplicavel=aplic, motivo_nao_aplicavel=motivo, ressalva_setor=ressalva,
        origem_cadastro=" + ".join(fontes), lacunas_cadastro=tuple(lac),
    )
    if piloto and piloto.emissor == eid:
        # curadoria do piloto (indústria, porte, nome) com aplicabilidade e identidade do cadastro
        emp = replace(piloto, pais=pais, setor_fonte=emp.setor_fonte, classe=emp.classe, sic=emp.sic,
                      aplicavel=aplic, motivo_nao_aplicavel=motivo, ressalva_setor=ressalva or piloto.ressalva_setor,
                      origem_cadastro=emp.origem_cadastro + " + PILOTOS (curadoria)",
                      lacunas_cadastro=tuple(x for x in lac if "indústria" not in x))
    return emp


def _completar(emp: Empresa, origem: str) -> Empresa:
    pais = emp.pais or ("BR" if emp.emissor.startswith("cvm:") else "US")
    return replace(emp, pais=pais, origem_cadastro=origem)


def _pais(emp: Empresa) -> str:
    return emp.pais or ("BR" if emp.emissor.startswith(("cvm:", "b3:")) else "US")


CONCEITOS_FLUXO = ["receita", "lucro_bruto", "ebit", "lair", "ir", "lucro_liquido", "fco", "capex",
                   "capex_arrendamento", "da", "dividendos_pagos", "recompras", "sbc"]
CONCEITOS_SALDO = ["patrimonio_liquido", "nao_controladores", "caixa", "aplicacoes_cp", "aplicacoes_lp_vj",
                   "aplicacoes_lp_custo", "emprestimos_cp", "emprestimos_lp", "divida_total", "divida_cp_extra",
                   "arrendamento_financeiro", "arrendamento_operacional", "acoes_em_circulacao"]

AVISO = ("Pesquisa, não recomendação. Elegibilidade para alocação depende da cascata (dívida cara e reserva antes) "
         "e de verificação independente.")


class Registro:
    """Acumula referências citáveis: fatos, séries e cálculos (com fórmula e insumos)."""

    def __init__(self) -> None:
        self.fatos: dict[str, dict] = {}
        self.series: dict[str, dict] = {}
        self.calculos: dict[str, dict] = {}

    def fato(self, f: F.Fato | None) -> str | None:
        if f is None:
            return None
        self.fatos[f.id] = f.ref()
        return f.id

    def serie(self, d: M.Dado) -> str:
        sid = "s" + hashlib.sha256(f"{d.serie}|{d.data}|{d.artefato}".encode()).hexdigest()[:11]
        self.series[sid] = d.ref()
        return sid

    def calc(self, nome: str, valor: float | None, formula: str, insumos: list[str]) -> str:
        cid = f"c:{nome}"
        self.calculos[cid] = {"valor": valor, "formula": formula, "insumos": [i for i in insumos if i]}
        return cid


def _abs_ou_none(f: F.Fato | None) -> float | None:
    return abs(f.valor) if f else None


def _saldo_em(c, emissor, conceito, fim: str, em: date) -> F.Fato | None:
    for f in reversed(F.conhecidos(c, emissor, conceito, em)):
        if f.inicio is None and f.fim == fim:
            return f
    return None


def _balanco(c, reg: Registro, emissor: str, fim: str, em: date) -> dict:
    """Capital investido e dívida numa data de balanço, com ids dos fatos.

    Componente ausente entra como zero na soma, mas fica listado em `faltando` (e vira lacuna no dossiê).
    """
    g = lambda k: _saldo_em(c, emissor, k, fim, em)
    partes = {k: g(k) for k in ("patrimonio_liquido", "nao_controladores", "caixa", "aplicacoes_cp",
                                "aplicacoes_lp_vj", "aplicacoes_lp_custo", "emprestimos_cp", "emprestimos_lp",
                                "divida_total", "divida_cp_extra", "arrendamento_financeiro", "arrendamento_operacional")}
    v = lambda k: partes[k].valor if partes[k] else 0.0
    divida = v("emprestimos_cp") + v("emprestimos_lp") + v("divida_total") + v("divida_cp_extra")
    arrend = v("arrendamento_financeiro") + v("arrendamento_operacional")
    caixa = v("caixa") + v("aplicacoes_cp") + v("aplicacoes_lp_vj") + v("aplicacoes_lp_custo")
    pl = v("patrimonio_liquido")
    # Na CVM o PL consolidado (2.03) já inclui não controladores; na SEC StockholdersEquity não inclui.
    minor = v("nao_controladores")
    pl_total = pl if emissor.startswith("cvm:") else pl + minor
    ic = pl_total + divida + arrend - caixa
    ids = [reg.fato(f) for f in partes.values() if f]
    return {"fim": fim, "divida": divida, "arrendamentos": arrend, "caixa": caixa, "pl_total": pl_total,
            "minoritarios": minor, "capital_investido": ic, "ids": ids,
            "faltando": [k for k, f in partes.items() if f is None]}


def _datas_balanco(c, emissor: str, em: date) -> list[str]:
    fs = F.conhecidos(c, emissor, "patrimonio_liquido", em)
    return sorted({f.fim for f in fs if f.inicio is None})


def _json_puro(x):
    """Normaliza para o que o JSON devolve (tuplas viram listas): pacote em memória == pacote lido do disco."""
    return json.loads(json.dumps(x, ensure_ascii=False, default=str))


def _point_in_time(em: date, limitacoes: list[str], hoje: date | None = None) -> dict:
    return {"data_base": em.isoformat(), "eh_historico": em < (hoje or date.today()), "point_in_time_integral": False,
            "limitacoes": list(dict.fromkeys(limitacoes))}


_MOEDA = re.compile(r"^([A-Z]{3})(?:$|/)")


def _checar_moeda(refs: dict[str, dict], moeda: str) -> None:
    ruins = sorted({(r["conceito"], r["unidade"]) for r in refs.values()
                    if _MOEDA.match(r.get("unidade") or "") and _MOEDA.match(r["unidade"]).group(1) != moeda})
    if ruins:
        raise MoedaIncompativel(f"fatos em moeda diferente de {moeda}: "
                                + ", ".join(f"{k} em {u}" for k, u in ruins[:5]) + " (sem conversão silenciosa)")


def diagnostico_nao_aplicavel(emp: Empresa, em: date, cobertura: dict | None = None, *, hoje: date | None = None) -> dict:
    """Pacote congelado sem DCF: explica por que o FCFF genérico não vale para este emissor."""
    motivo = emp.motivo_nao_aplicavel or "FCFF genérico não se aplica"
    lac = [f"FCFF não aplicável: {motivo}",
           "DCF, DCF reverso, cenários e sensibilidade não calculados: um número aqui seria enganoso",
           "método adequado (valor por patrimônio, lucro distribuível ou NAV) ainda não implementado no motor",
           *emp.lacunas_cadastro]
    pacote = {
        "metodo": VERSAO_METODO,
        "empresa": asdict(emp),
        "data_base": em.isoformat(),
        "aviso": AVISO,
        "aplicabilidade": {"aplicavel": False, "motivo": motivo, "ressalva_setor": emp.ressalva_setor},
        "preco": None,
        "premissas": {},
        "dcf_base": None,
        "reverso": {},
        "implicito": {},
        "cenarios": {},
        "sensibilidade": {},
        "falsificadores_candidatos": [],
        "cobertura": cobertura,
        "point_in_time": _point_in_time(em, ["diagnóstico sem números de mercado: nada a provar no tempo além do cadastro"], hoje),
        "entradas_congeladas": {"aplicavel": False},
        "lacunas": lac,
        "referencias": {"fatos": {}, "series": {}, "calculos": {}},
    }
    pacote = _json_puro(pacote)
    pacote["hash"] = hash_pacote(pacote)
    return pacote


def _preco(c, emp: Empresa, em: date, mercado_sqlite: Path | None, lac: list[str], *,
           agora: datetime | None = None) -> M.Dado:
    if emp.fonte_preco == "b3":
        d = M.preco_b3(c, emp.ticker, em, mercado_sqlite or config.home(criar=False) / "mercado.sqlite")
        lac.append("preço de fonte única (COTAHIST); sem conferência cruzada")
        return d
    try:
        d = M.preco_registrado(c, emp.ticker, em, moeda=emp.moeda)
        lac.append(f"preço de fonte única ({d.fonte}); sem conferência cruzada")
        return d
    except LookupError as erro:
        if os.environ.get("INVESTIR_YAHOO_AUTORIZADO") != "1":
            raise
        lac.append(f"sem preço registrado ({erro}); usado Yahoo autorizado")
    d = M.preco_yahoo(c, emp.ticker, em, agora=agora)
    lac.append("preço de fonte única e não oficial (Yahoo); conferir antes de qualquer decisão")
    return d


def montar(c: sqlite3.Connection, emp: Empresa, em: date, mercado_sqlite: Path | None = None,
           julgamentos: dict | None = None, *, exigir_historico_valido: bool = False,
           hoje: date | None = None, agora: datetime | None = None) -> dict:
    """Dossiê completo de `emp` com o que se sabia em `em`.

    Emissor fora do escopo do FCFF (banco, seguradora, holding financeira, FII, REIT, ETF) recebe pacote
    de diagnóstico. Falta de insumo mínimo levanta `InsumosInsuficientes`; com `exigir_historico_valido`,
    menos de 5 exercícios anuais também levanta (em vez de seguir com lacuna).

    `hoje`/`agora` são o relógio da consulta (defaults: data de hoje / agora real em UTC), propagado ao
    cache de artefatos, às regras point-in-time e à janela da taxa-base; testes injetam relógio simulado.
    """
    # Defaults idênticos aos anteriores: hoje local e relógio real UTC. Com `hoje` simulado, o relógio
    # dos artefatos acompanha a data (meio-dia UTC); com `agora` simulado, `hoje` é a data desse instante.
    if hoje is None and agora is None:
        hoje, agora = date.today(), datetime.now(UTC)
    elif agora is None:
        agora = datetime.combine(hoje, time(12, 0), tzinfo=UTC)
    elif hoje is None:
        hoje = agora.date()
    e = emp.emissor
    pais = _pais(emp)
    if not emp.aplicavel:
        cob = F.cobertura(c, e, CONCEITOS_FLUXO + CONCEITOS_SALDO, em) if e.startswith(("cvm:", "sec:")) else None
        return diagnostico_nao_aplicavel(emp, em, cob, hoje=hoje)
    reg = Registro()
    lac: list[str] = list(emp.lacunas_cadastro)
    pit: list[str] = ["fatos escolhidos por data de publicação <= data-base e fim do período <= data-base"]
    fonte_fatos = "CVM DFP/ITR (dados abertos)" if e.startswith("cvm:") else "SEC companyfacts (10-K/10-Q)"
    if e.startswith("cvm:"):
        pit.append("CVM: o arquivo aberto guarda só a versão mais recente de cada documento; a data de publicação "
                   "é a dessa versão (conservador, mas reapresentações antigas não são vistas)")
    cob = F.cobertura(c, e, CONCEITOS_FLUXO + CONCEITOS_SALDO, em)

    # ---------------------------------------------------------- histórico anual
    hist: dict[str, dict[str, float]] = {}
    anuais_ids: dict[str, dict[str, str]] = {}
    for k in CONCEITOS_FLUXO:
        for f in F.anuais(c, e, k, em):
            ano = f.fim[:10]
            hist.setdefault(ano, {})[k] = abs(f.valor) if k in ("da",) else f.valor
            anuais_ids.setdefault(ano, {})[k] = reg.fato(f)
    exercicios = sorted(hist)[-10:]
    if len(exercicios) < 5:
        msg = f"só {len(exercicios)} exercícios anuais conhecidos em {em}"
        if exigir_historico_valido:
            raise InsumosInsuficientes(["histórico de 5 exercícios"], [msg])
        lac.append(msg)

    ttm = {k: F.ttm(c, e, k, em) for k in CONCEITOS_FLUXO}
    for k, t in ttm.items():
        if t:
            for f in t.fatos:
                reg.fato(f)
            reg.calc(f"ttm_{k}", abs(t.valor) if k == "da" else t.valor, t.formula, [f.id for f in t.fatos])
        elif k in ("receita", "ebit", "lair", "ir", "fco", "capex"):
            lac.append(f"sem TTM de {k}")
    tv = lambda k: (abs(ttm[k].valor) if k == "da" else ttm[k].valor) if ttm.get(k) else None

    # ---------------------------------------------------------- insumos mínimos
    datas = _datas_balanco(c, e, em)
    acoes_f = F.saldo(c, e, "acoes_em_circulacao", em)
    faltando = [n for n, ok in (("receita TTM", tv("receita") is not None and tv("receita") > 0),
                                ("EBIT TTM", tv("ebit") is not None),
                                ("ações em circulação", acoes_f is not None and acoes_f.valor > 0),
                                ("balanço (patrimônio líquido)", bool(datas))) if not ok]
    if faltando:
        raise InsumosInsuficientes(faltando, lac)
    _checar_moeda(reg.fatos, emp.moeda)

    # ---------------------------------------------------------- balanço
    ult = datas[-1]
    bal = _balanco(c, reg, e, ult, em)
    for falta in bal["faltando"]:
        if falta in ("emprestimos_cp", "emprestimos_lp") and e.startswith("cvm:") or \
           falta in ("divida_total", "arrendamento_financeiro", "arrendamento_operacional") and e.startswith("sec:"):
            lac.append(f"balanço {ult}: {falta} ausente (tratado como zero)")
    if e.startswith("cvm:"):
        lac.append("arrendamentos (IFRS 16) não têm conta fixa na CVM; quando a companhia não usa 2.01.04.03/"
                   "2.02.01.03 o passivo fica em 'Outros' e não entra na dívida")
    bal_anuais = {d: _balanco(c, reg, e, d, em) for d in datas if d[5:] == ult[5:] or d[5:] in ("12-31", "06-30")}
    reg.fato(acoes_f)

    # ---------------------------------------------------------- métricas históricas (sem imputar zero)
    metr: list[dict] = []
    ano_ant = None
    for ano in exercicios:
        h = hist[ano]
        rec, eb = h.get("receita"), h.get("ebit")
        b = bal_anuais.get(ano)
        b_ant = bal_anuais.get(ano_ant) if ano_ant else None
        aliq = (h["ir"] / h["lair"]) if h.get("ir") is not None and h.get("lair") else None
        if aliq is not None:
            aliq = abs(aliq)
        ic_med = mean([x["capital_investido"] for x in (b, b_ant) if x]) if b else None
        capex_total = h["capex"] + (h.get("capex_arrendamento") or 0) if h.get("capex") is not None else None
        m = {
            "exercicio": ano, "receita": rec, "ebit": eb,
            "margem_ebit": eb / rec if rec and eb is not None else None,
            "crescimento": rec / hist[ano_ant]["receita"] - 1 if ano_ant and rec and hist[ano_ant].get("receita") else None,
            "aliquota_efetiva": aliq,
            "capital_investido": b["capital_investido"] if b else None,
            "roic": eb * (1 - min(max(aliq or 0.25, 0), 0.5)) / ic_med if eb is not None and ic_med and ic_med > 0 else None,
            "fco": h.get("fco"), "capex_total": capex_total, "da": h.get("da"),
            "fcf": h["fco"] - capex_total if h.get("fco") is not None and capex_total is not None else None,
            "reinvestimento_liquido": capex_total - h["da"] if capex_total is not None and h.get("da") is not None else None,
            "dividendos": h.get("dividendos_pagos"), "recompras": h.get("recompras"), "sbc": h.get("sbc"),
            "fatos": anuais_ids.get(ano, {}), "fatos_balanco": b["ids"] if b else [],
            "ausentes": [k for k in ("receita", "ebit", "fco", "capex", "da", "lair", "ir") if h.get(k) is None],
        }
        m["conversao_fcf_lucro"] = m["fcf"] / h["lucro_liquido"] if m["fcf"] is not None and h.get("lucro_liquido") else None
        m["vendas_sobre_capital"] = rec / ic_med if rec and ic_med and ic_med > 0 else None
        metr.append(m)
        ano_ant = ano
    sem_fcf = [m["exercicio"] for m in metr if m["fcf"] is None]
    if sem_fcf:
        lac.append(f"FCF histórico não calculado em {len(sem_fcf)} exercício(s) por falta de FCO ou capex (sem imputar zero)")

    def serie(k):
        return [m[k] for m in metr if m.get(k) is not None]

    rec_hist = [(m["exercicio"], m["receita"]) for m in metr if m["receita"]]
    cagr5 = cagr(rec_hist[-6][1], rec_hist[-1][1], 5) if len(rec_hist) >= 6 else None
    cagr10 = cagr(rec_hist[0][1], rec_hist[-1][1], len(rec_hist) - 1) if len(rec_hist) >= 8 else None
    reg.calc("cagr_receita_5a", cagr5, f"(receita {rec_hist[-1][0]} / receita {rec_hist[-6][0]})^(1/5) − 1" if cagr5 is not None else "n/d",
             [anuais_ids[a]["receita"] for a, _ in (rec_hist[-6:] if cagr5 is not None else [])][::5])
    reg.calc("cagr_receita_longo", cagr10, f"receita {rec_hist[0][0]}..{rec_hist[-1][0]}" if cagr10 is not None else "n/d",
             [anuais_ids[rec_hist[0][0]]["receita"], anuais_ids[rec_hist[-1][0]]["receita"]] if cagr10 is not None else [])
    margens5 = serie("margem_ebit")[-5:]
    roic5 = serie("roic")[-5:]
    aliq3 = [a for a in serie("aliquota_efetiva")[-3:] if 0 <= a <= 0.6]
    ult_ex = exercicios[-1] if exercicios else ttm["receita"].fim

    # vendas/capital marginal (5 anos): Δreceita / Δcapital investido
    s2c_marg = None
    anos_ic = [m for m in metr if m["capital_investido"] and m["receita"]]
    if len(anos_ic) >= 6:
        a0, a1 = anos_ic[-6], anos_ic[-1]
        dic = a1["capital_investido"] - a0["capital_investido"]
        s2c_marg = (a1["receita"] - a0["receita"]) / dic if dic > 0 else None
    s2c_medio = mean(serie("vendas_sobre_capital")[-5:]) if serie("vendas_sobre_capital") else None

    # ---------------------------------------------------------- mercado
    try:
        preco = _preco(c, emp, em, mercado_sqlite, lac, agora=agora)
    except LookupError as erro:
        raise InsumosInsuficientes([f"preço ({erro})"], lac) from erro
    if preco.unidade != emp.moeda:
        raise MoedaIncompativel(f"preço de {emp.ticker} em {preco.unidade}, emissor em {emp.moeda}")
    if (em - date.fromisoformat(preco.data)).days > 10:
        lac.append(f"preço de {preco.data}, {(em - date.fromisoformat(preco.data)).days} dias antes da data-base")
    sp = reg.serie(preco)
    acoes = acoes_f.valor
    if e.startswith("cvm:"):
        # escala da composição do capital conferida pelo LPA do último exercício
        luc = [f for f in F.anuais(c, e, "lucro_controladores", em)]
        lpa = [f for f in F.anuais(c, e, "lpa_basico", em)]
        ac_ano = _saldo_em(c, e, "acoes_em_circulacao", luc[-1].fim, em) if luc else None
        if luc and lpa and ac_ano and lpa[-1].fim == luc[-1].fim:
            from .cvm import escala_acoes
            k, nota = escala_acoes(ac_ano.valor, luc[-1].valor, lpa[-1].valor)
            reg.fato(luc[-1]), reg.fato(lpa[-1]), reg.fato(ac_ano)
            acoes *= k
            reg.calc("escala_acoes", k, nota, [luc[-1].id, lpa[-1].id, ac_ano.id])
            if "INCERTA" in nota or "não verificável" in nota:
                lac.append(nota)
        else:
            lac.append("escala das ações não conferida (sem LPA/lucro no último exercício)")
    mcap = preco.valor * acoes
    divida_total = bal["divida"] + bal["arrendamentos"]
    ev_mercado = mcap + divida_total + bal["minoritarios"] - bal["caixa"]
    reg.calc("valor_de_mercado", mcap, "preço × ações em circulação", [sp, acoes_f.id])
    reg.calc("ev_mercado", ev_mercado, "valor de mercado + dívida + arrendamentos + minoritários − caixa e aplicações",
             ["c:valor_de_mercado", *bal["ids"]])
    fcf_ttm = None
    if tv("fco") is not None and tv("capex") is not None:
        fcf_ttm = tv("fco") - tv("capex") - (tv("capex_arrendamento") or 0)
    else:
        lac.append("FCF yield TTM não calculado: " + " e ".join(k for k in ("fco", "capex") if tv(k) is None)
                   + " TTM ausente (sem imputar zero)")
    mult = {
        "ev_ebit_ttm": ev_mercado / tv("ebit") if tv("ebit") else None,
        "p_l_ttm": mcap / tv("lucro_liquido") if tv("lucro_liquido") else None,
        "fcf_yield_ttm": fcf_ttm / mcap if fcf_ttm is not None and mcap else None,
        "ev_receita_ttm": ev_mercado / tv("receita"),
    }
    formulas = {"ev_ebit_ttm": "EV / EBIT TTM", "p_l_ttm": "valor de mercado / lucro líquido TTM",
                "fcf_yield_ttm": "(FCO TTM − capex TTM − capex por arrendamento financeiro TTM, quando informado) / valor de mercado",
                "ev_receita_ttm": "EV / receita TTM"}
    for k, v in mult.items():
        reg.calc(k, v, formulas[k], ["c:ev_mercado", "c:valor_de_mercado", "c:ttm_ebit", "c:ttm_lucro_liquido",
                                     "c:ttm_fco", "c:ttm_capex"])

    # ---------------------------------------------------------- custo de capital
    pais_d = M.pais(c, emp.pais_damodaran, agora=agora)
    try:
        setor = M.setor(c, emp.industria_damodaran, agora=agora)
        industria = emp.industria_damodaran
    except LookupError:
        setor = M.setor(c, PADRAO, agora=agora)
        industria = PADRAO
        lac.append(f"indústria '{emp.industria_damodaran}' não está nas tabelas Damodaran: usado '{PADRAO}'")
    # Edição real de cada artefato Damodaran efetivamente usado em pais_d/setor (sem re-coletar na rede);
    # a recusa point-in-time é por artefato e as limitações entram deduplicadas no pacote.
    shas_damo: dict[str, str] = {}
    if pais_d:
        shas_damo["ctryprem.html"] = next(iter(pais_d.values())).artefato
    for chave_s, dado_s in setor.items():
        arq_s = chave_s.split(":", 1)[0]
        if arq_s in M.ARQUIVOS_DAMODARAN and arq_s not in shas_damo:
            shas_damo[arq_s] = dado_s.artefato
    edicoes = {
        arq: (M.edicao_do_artefato(c, arq, shas_damo[arq]) if arq in shas_damo
              else M.edicao_damodaran(c, arq, agora=agora))
        for arq in M.ARQUIVOS_DAMODARAN
    }
    for ed in edicoes.values():
        ok_damo, nota_damo = M.damodaran_disponivel_em(em, ed, hoje=hoje)
        if not ok_damo:
            pit.append(nota_damo)
    damo_pais = edicoes["ctryprem.html"].rotulo
    damo_wacc = " + ".join(dict.fromkeys((damo_pais, edicoes["Betas.html"].rotulo)))
    damo_eva = edicoes["EVA.html"].rotulo
    erp_total = pais_d["Equity Risk Premium"]
    crp = pais_d["Country Risk Premium"]
    spread = pais_d["Adj. Default Spread"]
    t_marg = pais_d["Corporate Tax Rate"]
    bu = setor["Betas.html:Unlevered beta corrected for cash"]
    for d in (erp_total, crp, spread, t_marg, bu):
        reg.serie(d)
    if emp.moeda == "USD":
        rf_d = M.rf_ust10(c, em, agora=agora)
        rf = rf_d.valor
        rf_formula = "UST 10 anos (FRED DGS10)"
        reg.serie(rf_d)
        g_t = min(0.035, rf)
        g_t_origem = "regra: 3,5% nominal em USD (crescimento nominal de longo prazo), limitado ao rf"
    else:
        rf_d = M.rf_prefixado(c, em, agora=agora)
        real_d = M.juro_real_ipca(c, em, agora=agora)
        reg.serie(rf_d), reg.serie(real_d)
        rf = rf_d.valor - spread.valor
        rf_formula = "Tesouro Prefixado ~10a − spread de default soberano (Damodaran): taxa sem risco em BRL"
        inflacao_impl = (1 + rf_d.valor) / (1 + real_d.valor) - 1
        reg.calc("inflacao_implicita", inflacao_impl, "(1 + prefixado) / (1 + IPCA+ real) − 1, vencimentos ~10a",
                 [reg.serie(rf_d), reg.serie(real_d)])
        g_t = min(inflacao_impl + 0.015, rf)
        g_t_origem = "regra: inflação implícita (Tesouro) + 1,5% real, limitado ao rf sem risco"
    reg.calc("rf", rf, rf_formula, [reg.serie(rf_d), reg.serie(spread)] if emp.moeda != "USD" else [reg.serie(rf_d)])
    erp = erp_total.valor - crp.valor + emp.fracao_receita_pais * crp.valor
    reg.calc("erp", erp, f"ERP maduro + λ·CRP, λ={emp.fracao_receita_pais} ({emp.fonte_fracao_receita})",
             [reg.serie(erp_total), reg.serie(crp)])
    beta = beta_realavancado(bu.valor, divida_total, mcap, t_marg.valor)
    reg.calc("beta", beta, f"β desalavancado setorial ({industria}) realavancado por Hamada com D/E de mercado",
             [reg.serie(bu), "c:valor_de_mercado"])
    kd = rf + spread.valor
    w = wacc(rf, beta, erp, kd, t_marg.valor, divida_total, mcap)
    reg.calc("wacc", w["wacc"], "Ke·E/(D+E) + Kd·(1−t)·D/(D+E); Ke = rf + β·ERP; Kd = rf + spread de default do país "
             "(peso da dívida < 5% torna Kd pouco relevante)", ["c:rf", "c:erp", "c:beta"])
    lac.append(f"ERP de Damodaran é da {edicoes['ctryprem.html'].descricao_edicao}; rf é de {rf_d.data}. Mistura de datas declarada")
    if len({(ed.data, ed.origem) for ed in edicoes.values()}) > 1:
        lac.append("edições Damodaran distintas por arquivo ("
                   + ", ".join(f"{a}={ed.data}" + (" (coletada)" if ed.origem == "coletado_em" else "")
                               for a, ed in edicoes.items())
                   + "); cada premissa cita a edição da fonte que usa")
    # Mesmo cálculo com outras exposições ao risco-país (λ), para o debate ver o intervalo e não só o ponto.
    alternativas = {}
    for lam in (0.0, 0.5, 1.0):
        erp_l = erp_total.valor - crp.valor + lam * crp.valor
        alternativas[f"lambda_{lam}"] = wacc(rf, beta, erp_l, kd, t_marg.valor, divida_total, mcap)["wacc"]
    reg.calc("wacc_por_lambda", None, "WACC com λ = 0 / 0,5 / 1 (exposição da receita ao risco-país): "
             + ", ".join(f"{k}={v:.4f}" for k, v in alternativas.items()), ["c:rf", "c:erp", "c:beta"])

    # ---------------------------------------------------------- taxa-base (só o que se sabia em `em`)
    if e.startswith("cvm:"):
        rec_x, ebit_x, fin = TB.series_br(c, em)
        amostra5 = TB.cagrs(rec_x, 5, emp.porte_minimo_taxa_base, fin)
        amostra10 = TB.cagrs(rec_x, 10, emp.porte_minimo_taxa_base, fin)
        marg_x = TB.margens_sustentadas(rec_x, ebit_x, 5, emp.porte_minimo_taxa_base, fin)
        fonte_tb = (f"CVM DFP publicada até {em.isoformat()}, consolidado, sem financeiras, "
                    f"receita inicial ≥ {_fmt_porte_tb(emp.porte_minimo_taxa_base, 'R$')}")
        pit.append("taxa-base CVM: só DFPs publicadas até a data-base, mas com viés de sobrevivência "
                   "(companhia que deixou de entregar DFP some da amostra)")
    else:
        # Janela dinâmica: de 2014 até o ano-calendário anterior ao da consulta (sem teto fixo).
        det = TB.series_us_detalhe(c, range(2014, em.year), em=em, hoje=hoje, agora=agora)
        rec_x = det["rec"]
        amostra5 = TB.cagrs(rec_x, 5, emp.porte_minimo_taxa_base)
        amostra10 = TB.cagrs(rec_x, 10, emp.porte_minimo_taxa_base)
        marg_x = []
        if det["motivo"] == "historico":
            fonte_tb = "SEC frames recusados (consulta histórica sem data de arquivamento)"
            pit.append(TB.LIMITACAO_FRAMES)
        elif det["motivo"] == "config_sec":
            if amostra5:
                fonte_tb = (f"SEC frames parciais do cache (novas coletas bloqueadas por configuração SEC), "
                            f"receita inicial ≥ {_fmt_porte_tb(emp.porte_minimo_taxa_base, 'US$')}")
                lac.append("taxa-base EUA incompleta: novas coletas de frames da SEC bloqueadas por configuração "
                           "(contato SEC não declarado)")
                pit.append("taxa-base EUA por frames da SEC: sem data de arquivamento; só aceitável em consulta do presente")
            else:
                fonte_tb = "SEC frames bloqueados por configuração (contato SEC não declarado); amostra vazia"
        elif em.year <= 2014:
            fonte_tb = "SEC frames: janela anual vazia (data-base em ou antes de 2014)"
        else:
            fonte_tb = (f"SEC frames CY2014-CY{em.year - 1} (Revenues/RevenueFromContract...), "
                        f"receita inicial ≥ {_fmt_porte_tb(emp.porte_minimo_taxa_base, 'US$')}")
            if det["anos_ausentes"]:
                fonte_tb += (f"; frames ausentes para {', '.join(det['anos_ausentes'])} "
                             "(anos excluídos da amostra, sem imputar zero)")
                lac.append(f"taxa-base EUA: frame da SEC ausente para {', '.join(det['anos_ausentes'])}; "
                           "ano(s) excluído(s) da amostra (lacuna declarada, sem erro nem zero)")
            pit.append("taxa-base EUA por frames da SEC: sem data de arquivamento; só aceitável em consulta do presente")
    if not amostra5:
        lac.append(f"taxa-base vazia ({fonte_tb}): crescimento usa só o histórico da empresa")
    mediana_tb5 = TB._quantis([a["g"] for a in amostra5])["p50"] if amostra5 else None
    reg.calc("taxa_base_5a", mediana_tb5, f"mediana do CAGR 5a de receita, {fonte_tb}", [])

    # ---------------------------------------------------------- premissas do caso-base (regras mecânicas)
    j = julgamentos or {}
    calc_fatos = f"cálculo sobre fatos {fonte_fatos}"
    g_base = [x for x in (cagr5, mediana_tb5) if x is not None]
    if g_base:
        g5 = mean(g_base)
        g5_origem = ("regressão à média: média simples entre CAGR 5a da empresa e mediana da taxa-base" if len(g_base) == 2
                     else "CAGR 5a da empresa (taxa-base vazia)" if cagr5 is not None
                     else "mediana da taxa-base (sem 6 exercícios para o CAGR 5a da empresa)")
    else:
        g5 = g_t
        g5_origem = "regra: sem CAGR 5a nem taxa-base, crescimento = g terminal"
        lac.append("crescimento 5a sem histórico nem taxa-base: usado o g terminal (premissa fraca)")
    if margens5:
        m_alvo, m_alvo_origem = mean(margens5), "média da margem EBIT dos últimos 5 exercícios"
    else:
        m_alvo, m_alvo_origem = tv("ebit") / tv("receita"), "margem EBIT TTM (sem margens anuais)"
        lac.append("margem-alvo = margem TTM: sem histórico anual de margem")
    s2c = s2c_marg if s2c_marg and 0.3 <= s2c_marg <= 10 else s2c_medio
    s2c_origem = "Δreceita/Δcapital investido em 5 anos (marginal); média se o marginal sair de [0,3; 10]"
    if s2c is None or s2c <= 0:
        if bal["capital_investido"] > 0:
            s2c, s2c_origem = tv("receita") / bal["capital_investido"], "receita TTM / capital investido do último balanço"
            lac.append("vendas/capital sem histórico: usado receita TTM / capital investido atual")
        else:
            raise InsumosInsuficientes(["vendas/capital (capital investido não positivo e sem histórico)"], lac)
    roc_setor = setor["EVA.html:ROC"]
    roic_t = max(mean([mean(roic5), roc_setor.valor]) if roic5 else roc_setor.valor, w["wacc"])
    roic_t_origem = ("média entre ROIC médio 5a da empresa e ROC do setor (Damodaran): vantagem decai pela metade; "
                     "piso = WACC (sem destruição de valor na perpetuidade)") if roic5 else \
        "ROC do setor (Damodaran), sem ROIC histórico da empresa; piso = WACC"
    moeda = emp.moeda
    d_ttm = ttm["receita"].fim
    d_ebit = ttm["ebit"].fim
    P = lambda valor, origem, refs, unidade, fonte, data: {"valor": valor, "origem": origem, "refs": refs,
                                                           "unidade": unidade, "fonte": fonte, "data": data}
    premissas = {
        "receita_base": P(tv("receita"), "TTM", ["c:ttm_receita"], moeda, f"fatos {fonte_fatos}", d_ttm),
        "margem_base": P(tv("ebit") / tv("receita"), "EBIT TTM / receita TTM", ["c:ttm_ebit", "c:ttm_receita"],
                         "fracao", calc_fatos, d_ebit),
        "crescimento_5a": P(g5, g5_origem, ["c:cagr_receita_5a", "c:taxa_base_5a"], "fracao_ao_ano",
                            f"{calc_fatos}; taxa-base: {fonte_tb}", ult_ex),
        "g_terminal": P(g_t, g_t_origem, ["c:rf"] + (["c:inflacao_implicita"] if emp.moeda != "USD" else []),
                        "fracao_ao_ano", f"regra do método sobre {rf_d.fonte}", rf_d.data),
        "margem_alvo": P(m_alvo, m_alvo_origem, [], "fracao", calc_fatos, ult_ex),
        "anos_convergencia": P(5, "regra: margem converge em 5 anos", [], "anos", "regra do método", em.isoformat()),
        "imposto_inicial": P(mean(aliq3) if aliq3 else t_marg.valor,
                             "média da alíquota efetiva (IR/LAIR) dos últimos 3 exercícios" if aliq3
                             else "alíquota marginal do país (Damodaran): sem alíquota efetiva válida", [],
                             "fracao", calc_fatos if aliq3 else damo_pais, ult_ex if aliq3 else t_marg.data),
        "imposto_terminal": P(t_marg.valor, "alíquota marginal do país (Damodaran)", [reg.serie(t_marg)], "fracao",
                              damo_pais, t_marg.data),
        "vendas_sobre_capital": P(s2c, s2c_origem, [], "razao", calc_fatos, ult_ex),
        "wacc_inicial": P(w["wacc"], "WACC calculado", ["c:wacc"], "fracao_ao_ano",
                          f"cálculo: {rf_d.fonte} + {damo_wacc}", rf_d.data),
        "wacc_terminal": P(w["wacc"], "regra: mesmo WACC (sem convergência de risco)", ["c:wacc"], "fracao_ao_ano",
                           f"cálculo: {rf_d.fonte} + {damo_wacc}", rf_d.data),
        "roic_terminal": P(roic_t, roic_t_origem, [reg.serie(roc_setor)], "fracao_ao_ano", f"{calc_fatos} + {damo_eva}",
                           roc_setor.data),
        "divida": P(divida_total, "empréstimos + arrendamentos no último balanço", bal["ids"], moeda,
                    f"fatos {fonte_fatos}", ult),
        "caixa": P(bal["caixa"], "caixa + aplicações financeiras no último balanço", bal["ids"], moeda,
                   f"fatos {fonte_fatos}", ult),
        "minoritarios": P(bal["minoritarios"], "não controladores no último balanço", bal["ids"], moeda,
                          f"fatos {fonte_fatos}", ult),
        "acoes": P(acoes, "ações em circulação (total − tesouraria / capa do 10-Q)", [acoes_f.id], "acoes",
                   f"fatos {fonte_fatos}", acoes_f.fim),
        "capital_investido_base": P(bal["capital_investido"], "PL total + dívida + arrendamentos − caixa", bal["ids"],
                                    moeda, calc_fatos, ult),
    }
    for k, v in j.items():
        premissas[k] = P(v["valor"], "JULGAMENTO: " + v["motivo"], v.get("refs", []), v.get("unidade") or
                         (premissas[k]["unidade"] if k in premissas else "n/d"), "julgamento declarado",
                         v.get("data") or em.isoformat())
    ent = Entradas(**{k: float(v["valor"]) if k != "anos_convergencia" else int(v["valor"]) for k, v in premissas.items()})
    _checar_moeda(reg.fatos, emp.moeda)

    # ---------------------------------------------------------- reverso, sensibilidade, cenários (função pura)
    congeladas = _json_puro({
        "versao": VERSAO_METODO, "aplicavel": True,
        "entradas": asdict(ent),
        "preco": preco.valor,
        "margens5": margens5,
        "taxa_base": {"fonte": fonte_tb, "amostra5": amostra5, "amostra10": amostra10, "margens": marg_x},
    })
    calc = _calcular(congeladas)
    rev_g = calc["reverso"]["crescimento_5a"]

    # ---------------------------------------------------------- falsificadores candidatos (checáveis)
    falsif = []
    if rev_g["raizes"]:
        prox_fim = _proximo_fim_ttm(ttm["receita"].fim)
        falsif.append({
            "id": "F1", "descricao": "receita TTM abaixo do caminho que o preço exige, um ano à frente",
            "metrica": "receita_ttm", "operador": "<", "limiar": ent.receita_base * (1 + rev_g["raizes"][0]) * 0.97,
            "periodo_fim_minimo": prox_fim, "checar_ate": (date.fromisoformat(prox_fim) + timedelta(days=75)).isoformat(),
            "origem": "c:reverso_crescimento (−3% de tolerância)",
        })
    if margens5:
        prox_ebit = _proximo_fim_ttm(ttm["ebit"].fim)
        falsif.append({
            "id": "F2", "descricao": "margem EBIT TTM abaixo do pior dos últimos 5 exercícios",
            "metrica": "margem_ebit_ttm", "operador": "<", "limiar": min(margens5),
            "periodo_fim_minimo": prox_ebit,
            "checar_ate": (date.fromisoformat(prox_ebit) + timedelta(days=75)).isoformat(),
            "origem": "histórico de margem",
        })

    pacote = {
        "metodo": VERSAO_METODO,
        "empresa": asdict(emp),
        "data_base": em.isoformat(),
        "aviso": AVISO,
        "aplicabilidade": {"aplicavel": True, "motivo": None, "ressalva_setor": emp.ressalva_setor},
        "preco": {"valor": preco.valor, "data": preco.data, "moeda": preco.unidade, "ref": sp, "fonte": preco.fonte,
                  "artefato": preco.artefato, "localizador": preco.localizador},
        "mercado": {"acoes": acoes, "valor_de_mercado": mcap, "ev": ev_mercado, "multiplos": mult},
        "balanco": {k: v for k, v in bal.items() if k != "ids"},
        "ttm": {k: (t.ref() | {"valor": abs(t.valor) if k == "da" else t.valor}) if t else None for k, t in ttm.items()},
        "historico": metr,
        "cobertura": cob,
        "custo_capital": {"rf": rf, "erp": erp, "beta": beta, "beta_desalavancado": bu.valor, "kd": kd,
                          "imposto_marginal": t_marg.valor, **w, "wacc_por_lambda": alternativas,
                          "industria_damodaran": industria,
                          "data_damodaran": max(edicoes.values(), key=lambda ed: (
                              date.fromisoformat(ed.data if len(ed.data) == 10 else ed.data + "-01"), len(ed.data))).data,
                          "edicoes_damodaran": {a: ed.ref() for a, ed in edicoes.items()}},
        "setor_damodaran": {k: v.valor for k, v in setor.items()},
        "premissas": premissas,
        **calc,
        "falsificadores_candidatos": falsif,
        "point_in_time": _point_in_time(em, pit, hoje),
        "entradas_congeladas": congeladas,
        "lacunas": list(dict.fromkeys(lac)),
        "referencias": {"fatos": reg.fatos, "series": reg.series, "calculos": reg.calculos},
    }
    pacote = _json_puro(pacote)
    pacote["hash"] = hash_pacote(pacote)
    return pacote


def _calcular(ec: dict) -> dict:
    """DCF, reverso, implícito, cenários e sensibilidade só a partir das entradas congeladas (sem banco nem rede)."""
    ent = Entradas(**ec["entradas"])
    preco = ec["preco"]
    tb = ec["taxa_base"]
    amostra5, amostra10, marg_x, fonte_tb = tb["amostra5"], tb["amostra10"], tb["margens"], tb["fonte"]
    margens5 = ec["margens5"]
    res = dcf(ent)
    rev_g = reverso(ent, "crescimento_5a", preco)
    rev_m = reverso(ent, "margem_alvo", preco)
    rev_w = reverso(ent, "wacc", preco)
    rev_s = reverso(ent, "vendas_sobre_capital", preco)

    def caminho(g5_):
        r = dcf(replace(ent, crescimento_5a=g5_))
        return {"cagr_5a": g5_, "cagr_10a": cagr(ent.receita_base, r.anos[-1].receita, 10),
                "receita_ano5": r.anos[4].receita, "receita_ano10": r.anos[-1].receita,
                "roic_ano10": r.roic_terminal_implicito}

    implicito = {}
    if len(rev_g.raizes) >= 1:  # raiz 0.0 é resposta válida ("o preço não exige crescimento"), não lacuna
        cam = caminho(rev_g.raizes[0])
        implicito = {
            **cam,
            "taxa_base_5a": TB.resumo(amostra5, "g", cam["cagr_5a"], "CAGR 5a de receita, " + fonte_tb),
            "taxa_base_10a": TB.resumo(amostra10, "g", cam["cagr_10a"], "CAGR 10a de receita, " + fonte_tb)
            if cam["cagr_10a"] is not None else {"descricao": "CAGR 10a indefinido", "n": 0},
        }
    if rev_m.raizes and marg_x:
        implicito["taxa_base_margem"] = TB.resumo(marg_x, "margem", rev_m.raizes[0], "margem EBIT média em 5a, " + fonte_tb)

    g_grade = [round(ent.crescimento_5a + d, 4) for d in (-0.06, -0.03, 0, 0.03, 0.06)]
    w_grade = [round(ent.wacc_inicial + d, 4) for d in (-0.02, -0.01, 0, 0.01, 0.02)]
    m_grade = [round(ent.margem_alvo + d, 4) for d in (-0.06, -0.03, 0, 0.03, 0.06)]
    s_grade = [round(ent.vendas_sobre_capital * k, 3) for k in (0.5, 0.75, 1, 1.5, 2)]
    sens = {
        "wacc_x_crescimento": {"linhas": w_grade, "colunas": g_grade,
                               "valores": sensibilidade(ent, "wacc", w_grade, "crescimento_5a", g_grade)},
        "margem_x_vendas_capital": {"linhas": m_grade, "colunas": s_grade,
                                    "valores": sensibilidade(ent, "margem_alvo", m_grade, "vendas_sobre_capital", s_grade)},
    }
    q5 = TB._quantis([a["g"] for a in amostra5]) if amostra5 else None
    cen = {}
    if q5 and margens5:
        for nome, g_, m_ in (("pessimista", q5["p25"], min(margens5)), ("base", ent.crescimento_5a, ent.margem_alvo),
                             ("otimista", q5["p75"], max(margens5))):
            r = dcf(replace(ent, crescimento_5a=g_, margem_alvo=m_))
            cen[nome] = {"crescimento_5a": g_, "margem_alvo": m_, "por_acao": r.por_acao,
                         "retorno_implicito_vs_preco": r.por_acao / preco - 1,
                         "regra": {"pessimista": "p25 da taxa-base e pior margem em 5a",
                                   "base": "caso-base mecânico", "otimista": "p75 da taxa-base e melhor margem em 5a"}[nome]}
    return _json_puro({
        "dcf_base": res.resumo(),
        "reverso": {"crescimento_5a": asdict(rev_g), "margem_alvo": asdict(rev_m), "wacc": asdict(rev_w),
                    "vendas_sobre_capital": asdict(rev_s)},
        "implicito": implicito,
        "cenarios": cen,
        "sensibilidade": sens,
    })


def reproduzir(pacote: dict) -> dict:
    """Refaz DCF, reverso, implícito, cenários, sensibilidade e hash só com `entradas_congeladas`.

    Função pura: não abre banco, disco nem rede. Se o banco mudou depois, o pacote reproduzido continua
    igual ao congelado; se alguém editou as entradas, o hash muda e denuncia.
    """
    p = deepcopy(pacote)
    p.pop("hash", None)
    ec = p.get("entradas_congeladas")
    if not isinstance(ec, dict):
        raise ValueError("pacote sem entradas_congeladas: não é reproduzível")
    if ec.get("aplicavel", True):
        for k, v in ec["entradas"].items():
            if k in p.get("premissas", {}) and p["premissas"][k]["valor"] != v:
                raise ValueError(f"premissa {k} diverge das entradas congeladas")
        p.update(_calcular(ec))
    p = _json_puro(p)
    p["hash"] = hash_pacote(p)
    return p


# ---------------------------------------------------------- pacote em disco
_TICKER_OK = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,19}$")
_ARQ = re.compile(r"^(\d{4}-\d{2}-\d{2})-([0-9a-f]{12})-pacote\.json$")


def _raiz_dossies(criar: bool) -> Path:
    return config.home(criar=criar) / "pesquisa" / "dossies"


def salvar_pacote(pacote: dict, destino: Path | None = None) -> Path:
    """Grava o pacote (gravação atômica) em `<destino>/{ticker}/{data_base}-{hash[:12]}-pacote.json`.

    `destino` padrão: `$INVESTIR_HOME/pesquisa/dossies`. Recusa pacote com hash que não confere.
    """
    if pacote.get("hash") != hash_pacote(pacote):
        raise ValueError("hash do pacote não confere: não gravo pacote adulterado")
    ticker = str(pacote["empresa"]["ticker"]).upper()
    if not _TICKER_OK.match(ticker):
        raise ValueError(f"ticker inválido para nome de arquivo: {ticker!r}")
    date.fromisoformat(pacote["data_base"])
    pasta = Path(destino) if destino is not None else _raiz_dossies(criar=True)
    pasta = pasta / ticker
    pasta.mkdir(parents=True, exist_ok=True)
    alvo = pasta / f"{pacote['data_base']}-{pacote['hash'][:12]}-pacote.json"
    with tempfile.NamedTemporaryFile("w", dir=pasta, delete=False, suffix=".tmp", encoding="utf-8") as fh:
        tmp = Path(fh.name)
        try:
            fh.write(json.dumps(pacote, ensure_ascii=False, default=str))
            fh.flush()
            os.fsync(fh.fileno())
        except BaseException:
            fh.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, alvo)
    finally:
        tmp.unlink(missing_ok=True)
    return alvo


def ler_pacote_ate(ticker: str, em: date | None = None, *, raiz_dossies: Path | None = None) -> tuple[Path, dict] | None:
    """Último pacote válido de `ticker` com data-base <= `em` (padrão: hoje). Somente leitura.

    Nunca cria pasta (`config.home(criar=False)`); ignora arquivo com nome fora do padrão, data-base
    posterior a `em`, JSON ilegível ou hash que não confere.
    """
    t = (ticker or "").upper()
    if not _TICKER_OK.match(t):
        return None
    em = em or date.today()
    pasta = (Path(raiz_dossies) if raiz_dossies is not None else _raiz_dossies(criar=False)) / t
    if not pasta.is_dir():
        return None
    candidatos = []
    for arq in pasta.iterdir():
        m = _ARQ.match(arq.name)
        if not m or not arq.is_file() or m.group(1) > em.isoformat():
            continue
        candidatos.append((m.group(1), arq.stat().st_mtime, arq, m.group(2)))
    for data, _, arq, prefixo in sorted(candidatos, reverse=True):
        try:
            p = json.loads(arq.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(p, dict) or p.get("data_base") != data or p.get("data_base", "9999") > em.isoformat():
            continue
        if p.get("hash") != hash_pacote(p) or not str(p.get("hash", "")).startswith(prefixo):
            continue
        return arq, p
    return None


def _proximo_fim_ttm(fim: str) -> str:
    d = date.fromisoformat(fim)
    try:
        return d.replace(year=d.year + 1).isoformat()
    except ValueError:
        return d.replace(year=d.year + 1, day=28).isoformat()


def hash_pacote(p: dict) -> str:
    corpo = {k: v for k, v in p.items() if k != "hash"}
    return hashlib.sha256(json.dumps(corpo, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


# ---------------------------------------------------------- falsificadores: avaliação mecânica
METRICAS = {
    "receita_ttm": lambda c, e, em: _ttm_val(c, e, "receita", em),
    "ebit_ttm": lambda c, e, em: _ttm_val(c, e, "ebit", em),
    "margem_ebit_ttm": lambda c, e, em: _razao(c, e, "ebit", "receita", em),
    "capex_sobre_receita_ttm": lambda c, e, em: _razao(c, e, "capex", "receita", em),
    "fco_ttm": lambda c, e, em: _ttm_val(c, e, "fco", em),
}


def _ttm_val(c, e, k, em):
    t = F.ttm(c, e, k, em)
    return (t.valor, t.fim, [f.id for f in t.fatos]) if t else None


def _razao(c, e, a, b, em):
    x, y = F.ttm(c, e, a, em), F.ttm(c, e, b, em)
    if not x or not y or x.fim != y.fim or not y.valor:
        return None
    return (x.valor / y.valor, x.fim, [f.id for f in (*x.fatos, *y.fatos)])


def avaliar_falsificador(c: sqlite3.Connection, emissor: str, f: dict, em: date) -> dict:
    """'pendente' até existir TTM com fim >= periodo_fim_minimo; depois 'disparou' ou 'nao_disparou'."""
    if f["metrica"] not in METRICAS:
        return {"estado": "invalido", "motivo": f"métrica desconhecida {f['metrica']}"}
    r = METRICAS[f["metrica"]](c, emissor, em)
    if r is None or r[1] < f["periodo_fim_minimo"]:
        atrasado = em.isoformat() > f["checar_ate"]
        return {"estado": "atrasado" if atrasado else "pendente", "ultimo": r[:2] if r else None}
    v, fim, ids = r
    ops = {"<": v < f["limiar"], "<=": v <= f["limiar"], ">": v > f["limiar"], ">=": v >= f["limiar"]}
    if f["operador"] not in ops:
        return {"estado": "invalido", "motivo": f"operador {f['operador']}"}
    return {"estado": "disparou" if ops[f["operador"]] else "nao_disparou", "valor": v, "periodo_fim": fim, "fatos": ids}
