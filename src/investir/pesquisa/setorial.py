"""Piloto setorial de software: contrato fechado e cálculo determinístico.

O contrato é um dado versionado. A validação só confere forma, enumeração e o mapa
já existente da CVM e da SEC. Não avalia expressão, não importa módulo citado na
definição e não despacha código vindo da configuração.

Indicadores do piloto:
  crescimento anual da receita = receita do exercício / receita do exercício anterior − 1
  margem bruta do exercício = lucro bruto / receita, no mesmo intervalo

Os dois usam fatos consolidados conhecidos na data de corte (publicação e fim do
período até a data; versão de documento posterior à data-base fica de fora).
Entradas finitas cujo quociente não cabe em float (inf, nan ou OverflowError)
viram lacuna só daquele indicador.
Outro setor não é calculado.
"""

from __future__ import annotations

import math
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta

from ..teses.modelo import hash_conteudo
from . import cvm, fatos as F
from . import sec

VERSAO = "piloto-software-1"
SETOR = "software"
DIAS_VALIDADE = 548
UNIDADE = "percentual"
DIAS_SEMANAS_ANUAIS = (364, 371)  # 52 e 53 semanas exatas; nenhum outro comprimento prova exercício anual
PERIODO_FISCAL = "exercicio_anual_12_meses"

OPERACOES = frozenset({"crescimento_anual_receita", "margem_bruta_exercicio"})
FORMAS_ANUAIS_SEC = frozenset(f for f in sec.FORMS if f in {"10-K", "10-K/A", "20-F", "20-F/A", "40-F"})
PREFIXOS_SUSTENTADOS = ("Fundamentus", "SEC SIC", "Classificação informada")

_CHAVES_PROIBIDAS = frozenset({
    "expr", "expressao", "expressão", "formula", "fórmula", "codigo", "código",
    "import", "modulo", "módulo", "eval", "exec", "callable", "__import__",
})
_ESCALA_CVM = re.compile(r"VL_CONTA=\S+ (\S+)")


class ContratoInvalido(ValueError):
    """A definição do piloto não passou na validação fechada."""


class DenominadorInvalido(ValueError):
    """Denominador zero, negativo ou não finito."""


class NumeroNaoFinito(ValueError):
    """Entrada ou quociente que não cabe em float finito."""


def crescimento_anual_receita(atual: float, anterior: float) -> float:
    """Variação do exercício contra o exercício anterior, em fração (0,10 = 10%)."""
    _exigir_finitos(atual, anterior)
    if anterior <= 0:
        raise DenominadorInvalido("denominador inválido")
    try:
        resultado = atual / anterior - 1.0
    except OverflowError as exc:
        raise NumeroNaoFinito("número não finito") from exc
    if not _eh_finito(resultado):
        raise NumeroNaoFinito("número não finito")
    return resultado


def margem_bruta_exercicio(lucro_bruto: float, receita: float) -> float:
    """Lucro bruto sobre a receita do mesmo exercício, em fração (0,10 = 10%)."""
    _exigir_finitos(lucro_bruto, receita)
    if receita <= 0:
        raise DenominadorInvalido("denominador inválido")
    try:
        resultado = lucro_bruto / receita
    except OverflowError as exc:
        raise NumeroNaoFinito("número não finito") from exc
    if not _eh_finito(resultado):
        raise NumeroNaoFinito("número não finito")
    return resultado


def _eh_finito(valor) -> bool:
    """False para inf, nan e inteiro que não converte para float."""
    try:
        return math.isfinite(valor)
    except OverflowError:
        return False


def _exigir_finitos(*valores: float) -> None:
    for v in valores:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not _eh_finito(v):
            raise NumeroNaoFinito("número não finito")


LIMITACOES = (
    "Consolidação: usa só o demonstrativo consolidado (DFP _con ou companyfacts da entidade) e não separa controlada nem combinação de negócios.",
    "Calendário fiscal: exige exercício de 12 meses civis exatos (fim na véspera do aniversário do início) ou de 52/53 semanas exatas (364/371 dias), e par de exercícios consecutivos sem lacuna nem sobreposição; mudança de calendário ou de fim de exercício não é ajustada.",
    "Aquisições: o crescimento da receita consolidada inclui aquisições e não mede crescimento orgânico.",
    "Reconhecimento de receita: a conta da DRE ou a tag de receita e GrossProfit não descreve a política de reconhecimento.",
    "Receita recorrente exige dado próprio; não é derivada da receita consolidada.",
    "A saúde de um segmento exige dado próprio; o consolidado não a mede.",
)

REFERENCIAS_PUBLICAS = (
    {
        "mercado": "BR",
        "papel": "demonstracao",
        "emissor": "TOTVS S.A.",
        "identificador": "CD_CVM 19992",
        "ticker": "TOTS3",
        "documento": "DFP consolidado",
        "url": "https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/DFP/DADOS/dfp_cia_aberta_2025.zip",
        "nota": "Contas 3.01 e 3.03 da DRE consolidada. O SETOR_ATIV CVM é Comunicação e Informática, classificação ampla: sozinha não sustenta o piloto. A classificação sustentada no mercado é Programas e Serviços.",
    },
    {
        "mercado": "US",
        "papel": "demonstracao",
        "emissor": "MICROSOFT CORP",
        "identificador": "CIK 0000789019",
        "ticker": "MSFT",
        "documento": "10-K companyfacts",
        "url": "https://data.sec.gov/api/xbrl/companyfacts/CIK0000789019.json",
        "nota": "SIC 7372 Services-Prepackaged Software. Receita na ordem do coletor e GrossProfit. O cálculo de teste usa emissores artificiais com a mesma proveniência e não baixa este arquivo.",
    },
)


def _definicao() -> dict:
    return {
        "id": SETOR,
        "versao": VERSAO,
        "setor": SETOR,
        "referencias_publicas": [dict(r) for r in REFERENCIAS_PUBLICAS],
        "indicadores": [
            {
                "id": "crescimento_anual_receita",
                "operacao": "crescimento_anual_receita",
                "insumos": (
                    {"conceito": "receita", "papel": "atual"},
                    {"conceito": "receita", "papel": "anterior"},
                ),
                "unidade": UNIDADE,
                "representacao": "fracao",
                "periodo_fiscal": PERIODO_FISCAL,
                "validade": {"regra": "dias_apos_publicacao", "dias": DIAS_VALIDADE},
                "fontes": _fontes(),
                "limitacoes": list(LIMITACOES),
            },
            {
                "id": "margem_bruta_exercicio",
                "operacao": "margem_bruta_exercicio",
                "insumos": (
                    {"conceito": "lucro_bruto", "papel": "numerador"},
                    {"conceito": "receita", "papel": "denominador"},
                ),
                "unidade": UNIDADE,
                "representacao": "fracao",
                "periodo_fiscal": PERIODO_FISCAL,
                "validade": {"regra": "dias_apos_publicacao", "dias": DIAS_VALIDADE},
                "fontes": _fontes(),
                "limitacoes": list(LIMITACOES),
            },
        ],
    }


def _fontes() -> dict:
    return {
        "BR": {
            "provedor": "cvm",
            "documento": "DFP",
            "consolidado": True,
            "moeda": "BRL",
            "contas": {"receita": "3.01", "lucro_bruto": "3.03"},
        },
        "US": {
            "provedor": "sec",
            "documento": "10-K",
            "consolidado": True,
            "moeda": "USD",
            "tags": {
                "receita": list(sec.TAGS["receita"][0]),
                "lucro_bruto": list(sec.TAGS["lucro_bruto"][0]),
            },
        },
    }


_INSUMOS = {
    "crescimento_anual_receita": (
        {"conceito": "receita", "papel": "atual"},
        {"conceito": "receita", "papel": "anterior"},
    ),
    "margem_bruta_exercicio": (
        {"conceito": "lucro_bruto", "papel": "numerador"},
        {"conceito": "receita", "papel": "denominador"},
    ),
}
_CHAVES_RAIZ = frozenset({"id", "versao", "setor", "indicadores", "referencias_publicas"})
_CHAVES_INDICADOR = frozenset({
    "id", "operacao", "insumos", "unidade", "representacao", "periodo_fiscal", "validade", "fontes", "limitacoes",
})
_CHAVES_FONTE_BR = frozenset({"provedor", "documento", "consolidado", "moeda", "contas"})
_CHAVES_FONTE_US = frozenset({"provedor", "documento", "consolidado", "moeda", "tags"})
_CHAVES_REF = frozenset({"mercado", "papel", "emissor", "identificador", "ticker", "documento", "url", "nota"})


def _proibir_codigo(obj) -> None:
    if isinstance(obj, dict):
        for chave, valor in obj.items():
            if not isinstance(chave, str) or chave.strip().lower() in _CHAVES_PROIBIDAS or chave.startswith("_"):
                raise ContratoInvalido("definição contém chave de código ou expressão")
            _proibir_codigo(valor)
        return
    if isinstance(obj, (list, tuple)):
        for item in obj:
            _proibir_codigo(item)
        return
    if isinstance(obj, str):
        baixo = obj.lower()
        if ("eval(" in baixo or "exec(" in baixo or "__import__" in baixo
                or baixo.startswith("import ") or baixo.startswith("from ")):
            raise ContratoInvalido("definição contém expressão ou import")
        return
    if isinstance(obj, bool) or obj is None or isinstance(obj, int):
        return
    if isinstance(obj, float):
        if not math.isfinite(obj):
            raise ContratoInvalido("número não finito na definição")
        return
    raise ContratoInvalido("definição contém tipo não declarativo")


def validar_definicao(dados) -> dict:
    """Confere a definição fechada do piloto. Não executa fórmula nem importa código."""
    if not isinstance(dados, dict):
        raise ContratoInvalido("definição deve ser um mapeamento")
    _proibir_codigo(dados)
    if set(dados) != _CHAVES_RAIZ:
        raise ContratoInvalido("contrato não é o conjunto fechado de campos")
    if dados["id"] != SETOR or dados["versao"] != VERSAO or dados["setor"] != SETOR:
        raise ContratoInvalido("piloto fechado: identificador, versão ou setor não admitido")
    indicadores = dados["indicadores"]
    if not isinstance(indicadores, (list, tuple)) or len(indicadores) != 2:
        raise ContratoInvalido("o piloto tem exatamente dois indicadores")
    ids = []
    for ind in indicadores:
        if not isinstance(ind, dict) or set(ind) != _CHAVES_INDICADOR:
            raise ContratoInvalido("indicador fora do conjunto fechado de campos")
        if ind["id"] not in OPERACOES or ind["operacao"] != ind["id"]:
            raise ContratoInvalido("operação não enumerada")
        if list(ind["insumos"]) != [dict(x) for x in _INSUMOS[ind["id"]]]:
            raise ContratoInvalido("insumos não conferem com a operação")
        if ind["unidade"] != UNIDADE or ind["representacao"] != "fracao" or ind["periodo_fiscal"] != PERIODO_FISCAL:
            raise ContratoInvalido("unidade, representação ou período fiscal não admitido")
        validade = ind["validade"]
        if validade != {"regra": "dias_apos_publicacao", "dias": DIAS_VALIDADE}:
            raise ContratoInvalido("validade fora da regra fechada do piloto")
        if list(ind["limitacoes"]) != list(LIMITACOES):
            raise ContratoInvalido("limitações do indicador foram alteradas")
        _validar_fontes(ind["fontes"])
        ids.append(ind["id"])
    if ids != ["crescimento_anual_receita", "margem_bruta_exercicio"]:
        raise ContratoInvalido("indicadores fora da ordem fechada do piloto")
    refs = dados["referencias_publicas"]
    esperadas = [dict(r) for r in REFERENCIAS_PUBLICAS]
    if not isinstance(refs, (list, tuple)) or [dict(r) for r in refs] != esperadas:
        raise ContratoInvalido("referências públicas do piloto foram alteradas")
    for ref in refs:
        if not isinstance(ref, dict) or set(ref) != _CHAVES_REF:
            raise ContratoInvalido("referência pública fora do conjunto fechado")
        if not str(ref["url"]).startswith("https://"):
            raise ContratoInvalido("referência pública sem URL https")
    return {
        "id": SETOR, "versao": VERSAO, "setor": SETOR,
        "validade_dias": DIAS_VALIDADE, "limitacoes": list(LIMITACOES),
        "referencias_publicas": [dict(r) for r in REFERENCIAS_PUBLICAS],
        "indicadores": ["crescimento_anual_receita", "margem_bruta_exercicio"],
    }


def _validar_fontes(fontes) -> None:
    if not isinstance(fontes, dict) or set(fontes) != {"BR", "US"}:
        raise ContratoInvalido("fonte por mercado incompleta")
    br, us = fontes["BR"], fontes["US"]
    if not isinstance(br, dict) or set(br) != _CHAVES_FONTE_BR or not isinstance(us, dict) or set(us) != _CHAVES_FONTE_US:
        raise ContratoInvalido("fonte por mercado fora do conjunto fechado")
    if br != {"provedor": "cvm", "documento": "DFP", "consolidado": True, "moeda": "BRL",
              "contas": {"receita": "3.01", "lucro_bruto": "3.03"}}:
        raise ContratoInvalido("fonte BR não confere com a DRE consolidada")
    if cvm.CONTAS["DRE"].get("3.01") != "receita" or cvm.CONTAS["DRE"].get("3.03") != "lucro_bruto":
        raise ContratoInvalido("mapa CVM divergente das contas do piloto")
    tags = {"receita": list(sec.TAGS["receita"][0]), "lucro_bruto": list(sec.TAGS["lucro_bruto"][0])}
    if us != {"provedor": "sec", "documento": "10-K", "consolidado": True, "moeda": "USD", "tags": tags}:
        raise ContratoInvalido("fonte EUA não confere com as tags do companyfacts")


@dataclass(frozen=True)
class Piloto:
    id: str
    versao: str
    setor: str
    validade_dias: int
    limitacoes: tuple[str, ...]
    referencias_publicas: tuple[dict, ...]
    indicadores: tuple[str, ...]


def carregar(dados: dict | None = None) -> Piloto:
    bruto = validar_definicao(_definicao() if dados is None else dados)
    return Piloto(
        id=bruto["id"], versao=bruto["versao"], setor=bruto["setor"], validade_dias=bruto["validade_dias"],
        limitacoes=tuple(bruto["limitacoes"]), referencias_publicas=tuple(bruto["referencias_publicas"]),
        indicadores=tuple(bruto["indicadores"]),
    )


PILOTO = carregar()


def classificacao_sustentada(setor: str | None, setor_fonte: str | None, esperado: str = SETOR) -> tuple[bool, str]:
    """Classificação específica do vocabulário. A classificação ampla da CVM não sustenta."""
    if setor != esperado:
        return False, "setor diferente do piloto" if setor else "setor ausente"
    fonte = (setor_fonte or "").strip()
    baixo = fonte.lower()
    if (not fonte or "incerto" in baixo or "origem incerta" in baixo
            or fonte.startswith(("CVM SETOR_ATIV", "Legado"))):
        return False, "classificação não sustentada"
    if fonte.startswith(PREFIXOS_SUSTENTADOS):
        return True, fonte
    return False, "fonte de classificação insuficiente"


def avaliar(cp, emissor: str, em: date, *, setor: str = SETOR) -> dict:
    """Calcula o piloto para um emissor na data de corte, ou recusa setor alheio."""
    if setor != SETOR:
        return _recusa_setor(setor)
    mercado = _mercado(emissor)
    base = {
        "aplicado": True, "cobertura": "piloto", "motivo": None, "setor": SETOR, "piloto": SETOR,
        "versao": VERSAO, "emissor": emissor, "data_base": em.isoformat(), "mercado": mercado,
        "limitacoes": list(LIMITACOES),
        "lacunas_estruturais": [
            "Receita recorrente exige dado próprio.",
            "A saúde de um segmento exige dado próprio.",
        ],
        "referencias_publicas": [dict(r) for r in REFERENCIAS_PUBLICAS],
        "ignorados": [], "indicadores": [],
    }
    if mercado is None or cp is None:
        base["indicadores"] = [_lacuna(i, "cobertura insuficiente") for i in PILOTO.indicadores]
        return base
    try:
        posteriores = _artefatos_posteriores(cp, emissor, em)
        receita, ign_r = _partir(cp, emissor, "receita", em, posteriores)
        bruto, ign_b = _partir(cp, emissor, "lucro_bruto", em, posteriores)
        nao_anuais = _artefatos_nao_anuais(cp, emissor)
    except sqlite3.Error:
        base["indicadores"] = [_lacuna(i, "cobertura insuficiente") for i in PILOTO.indicadores]
        return base
    base["ignorados"] = ign_r + ign_b
    crescimento = _crescimento(receita, ign_r, mercado, em, nao_anuais)
    margem = _margem(receita, bruto, ign_r, ign_b, mercado, em, nao_anuais)
    base["indicadores"] = [crescimento, margem]
    return base


def _recusa_setor(setor: str) -> dict:
    return {
        "aplicado": False, "cobertura": "pendente", "motivo": "setor alheio ao piloto",
        "setor_pedido": setor, "piloto": None, "versao": VERSAO, "indicadores": [],
        "limitacoes": [], "ignorados": [], "referencias_publicas": [],
    }


def _mercado(emissor: str) -> str | None:
    if not isinstance(emissor, str):
        return None
    if emissor.startswith("cvm:") and emissor[4:].isdigit() and int(emissor[4:]) > 0:
        return "BR"
    if emissor.startswith("sec:") and len(emissor) == 14 and emissor[4:].isdigit() and int(emissor[4:]) > 0:
        return "US"
    return None


def _artefatos_posteriores(cp, emissor: str, em: date) -> set[str]:
    try:
        rows = cp.execute(
            "SELECT artefato_sha256 FROM documento_versoes WHERE emissor=? AND publicado_em>?",
            (emissor, em.isoformat()),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return set()
        raise
    return {r[0] for r in rows}


def _artefatos_nao_anuais(cp, emissor: str) -> frozenset:
    try:
        rows = cp.execute(
            "SELECT artefato_sha256 FROM documento_versoes WHERE emissor=? AND periodo_tipo<>'anual'", (emissor,),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return frozenset()
        raise
    return frozenset(r[0] for r in rows)


def _partir(cp, emissor: str, conceito: str, em: date, posteriores: set[str]) -> tuple[list[F.Fato], list[dict]]:
    """Mesma regra de `fatos.conhecidos`, com a versão de documento posterior removida antes de colapsar o período."""
    rows = cp.execute(
        "SELECT * FROM fatos WHERE emissor=? AND conceito=? ORDER BY publicado_em, id",
        (emissor, conceito),
    ).fetchall()
    corte = em.isoformat()
    usaveis: dict[tuple, F.Fato] = {}
    ignorados = []
    for r in rows:
        fato = F.Fato(**dict(r))
        if fato.publicado_em > corte or fato.artefato in posteriores or fato.fim > corte:
            if fato.publicado_em > corte or fato.artefato in posteriores:
                ignorados.append(_ignorado(fato, "versão posterior à data-base"))
            continue
        usaveis[(fato.inicio, fato.fim)] = fato
    return sorted(usaveis.values(), key=lambda f: (f.fim, f.inicio or "", f.id)), ignorados


def _ignorado(fato: F.Fato, motivo: str) -> dict:
    return {"fato": fato.id, "conceito": fato.conceito, "valor": fato.valor, "documento": fato.documento,
            "artefato": fato.artefato, "publicado_em": fato.publicado_em, "inicio": fato.inicio, "fim": fato.fim,
            "motivo": motivo}


def _crescimento(receita: list[F.Fato], ignorados: list[dict], mercado: str, em: date, na: frozenset = frozenset()) -> dict:
    pronto = _par_anual(receita, mercado, na)
    if pronto is None:
        return _lacuna("crescimento_anual_receita", _motivo_sem_par(receita, ignorados, mercado, na))
    atual, anterior = pronto
    # MIL e UNIDADE são escalas válidas da DFP, mas não se misturam no mesmo cálculo.
    if _escala(atual, mercado) != _escala(anterior, mercado):
        return _lacuna("crescimento_anual_receita", "unidade incompatível", (anterior, atual))
    fatos = (anterior, atual)
    try:
        valor = crescimento_anual_receita(atual.valor, anterior.valor)
    except DenominadorInvalido:
        return _lacuna("crescimento_anual_receita", "denominador inválido", fatos)
    except (NumeroNaoFinito, OverflowError):
        return _lacuna("crescimento_anual_receita", "número não finito", fatos,
                       _validade(max(atual.publicado_em, anterior.publicado_em), em))
    validade = _validade(max(atual.publicado_em, anterior.publicado_em), em)
    if validade["vencida"]:
        return _lacuna("crescimento_anual_receita", "validade vencida", fatos, validade)
    metodo = (f"crescimento_anual_receita({_num(atual.valor)}, {_num(anterior.valor)}) "
              f"= {_num(atual.valor)}/{_num(anterior.valor)} - 1 = {_num(valor)}")
    return _calculado("crescimento_anual_receita", valor, metodo, fatos, validade, em, {
        "inicio": atual.inicio, "fim": atual.fim, "calendario": _calendario_anual(atual),
        "anterior": {"inicio": anterior.inicio, "fim": anterior.fim},
    })


def _margem(receita: list[F.Fato], bruto: list[F.Fato], ign_receita: list[dict], ignorados: list[dict],
            mercado: str, em: date, na: frozenset = frozenset()) -> dict:
    atual = _ultimo_anual_valido(receita, mercado, na)
    if atual is None:
        motivo = _motivo_sem_anual(receita, mercado, na)
        if not receita and ign_receita and motivo == "cobertura insuficiente":
            motivo = "versão posterior à data-base"
        return _lacuna("margem_bruta_exercicio", motivo)
    mesmo = [f for f in bruto if f.inicio == atual.inicio and f.fim == atual.fim]
    if not mesmo:
        posterior_no_intervalo = any(i["inicio"] == atual.inicio and i["fim"] == atual.fim for i in ignorados)
        if posterior_no_intervalo and not any(f.inicio == atual.inicio and f.fim == atual.fim for f in bruto):
            return _lacuna("margem_bruta_exercicio", "versão posterior à data-base")
        if bruto:
            return _lacuna("margem_bruta_exercicio", "período incompatível")
        return _lacuna("margem_bruta_exercicio", "cobertura insuficiente")
    lb = mesmo[-1]
    problema = _problema_medida(lb, mercado, na)
    if problema:
        return _lacuna("margem_bruta_exercicio", problema, (atual, lb))
    if lb.unidade != atual.unidade or _escala(lb, mercado) != _escala(atual, mercado):
        return _lacuna("margem_bruta_exercicio", "unidade incompatível", (atual, lb))
    fatos_medida = (lb, atual)
    try:
        valor = margem_bruta_exercicio(lb.valor, atual.valor)
    except DenominadorInvalido:
        return _lacuna("margem_bruta_exercicio", "denominador inválido", fatos_medida)
    except (NumeroNaoFinito, OverflowError):
        return _lacuna("margem_bruta_exercicio", "número não finito", fatos_medida,
                       _validade(max(atual.publicado_em, lb.publicado_em), em))
    validade = _validade(max(atual.publicado_em, lb.publicado_em), em)
    fatos = (atual, lb)
    if validade["vencida"]:
        return _lacuna("margem_bruta_exercicio", "validade vencida", fatos, validade)
    metodo = (f"margem_bruta_exercicio({_num(lb.valor)}, {_num(atual.valor)}) "
              f"= {_num(lb.valor)}/{_num(atual.valor)} = {_num(valor)}")
    return _calculado("margem_bruta_exercicio", valor, metodo, fatos, validade, em, {
        "inicio": atual.inicio, "fim": atual.fim, "calendario": _calendario_anual(atual),
    })


def _par_anual(fatos: list[F.Fato], mercado: str, na: frozenset = frozenset()) -> tuple[F.Fato, F.Fato] | None:
    if not fatos:
        return None
    atual = max(fatos, key=lambda f: (f.fim, f.inicio or "", f.id))
    if not _anual(atual) or _problema_medida(atual, mercado, na):
        return None
    anteriores = [f for f in fatos if f is not atual and _comparavel(atual, f) and _problema_medida(f, mercado, na) is None]
    if not anteriores:
        return None
    return atual, max(anteriores, key=lambda f: (f.publicado_em, f.id))


def _ultimo_anual_valido(fatos: list[F.Fato], mercado: str, na: frozenset = frozenset()) -> F.Fato | None:
    validos = [f for f in fatos if _anual(f) and _problema_medida(f, mercado, na) is None]
    if not validos:
        return None
    ultimo = max(fatos, key=lambda f: (f.fim, f.inicio or "", f.id))
    if ultimo not in validos:
        return None
    return ultimo


def _motivo_sem_par(fatos: list[F.Fato], ignorados: list[dict], mercado: str, na: frozenset = frozenset()) -> str:
    if not fatos:
        return "versão posterior à data-base" if ignorados else "cobertura insuficiente"
    atual = max(fatos, key=lambda f: (f.fim, f.inicio or "", f.id))
    if not _anual(atual):
        return "período incompatível"
    problema = _problema_medida(atual, mercado, na)
    if problema:
        return problema
    anteriores = [f for f in fatos if f is not atual and _comparavel(atual, f)]
    if not anteriores:
        return "período incompatível" if len(fatos) > 1 else "cobertura insuficiente"
    return _problema_medida(max(anteriores, key=lambda f: (f.publicado_em, f.id)), mercado, na) or "cobertura insuficiente"


def _motivo_sem_anual(fatos: list[F.Fato], mercado: str, na: frozenset = frozenset()) -> str:
    if not fatos:
        return "cobertura insuficiente"
    ultimo = max(fatos, key=lambda f: (f.fim, f.inicio or "", f.id))
    if not _anual(ultimo):
        return "período incompatível"
    return _problema_medida(ultimo, mercado, na) or "cobertura insuficiente"


def _intervalo(fato: F.Fato) -> tuple[date, date] | None:
    try:
        ini, fim = date.fromisoformat(fato.inicio or ""), date.fromisoformat(fato.fim or "")
    except (TypeError, ValueError):
        return None
    return (ini, fim) if ini <= fim else None


def _aniversario(dia: date) -> date:
    """Mesmo dia civil um ano depois; 29/02 aniversaria em 01/03 no ano não bissexto."""
    try:
        return dia.replace(year=dia.year + 1)
    except ValueError:
        return date(dia.year + 1, 3, 1)


def _calendario_anual(fato: F.Fato) -> str | None:
    """Como o intervalo prova ser exercício anual; durações entre 365 e 370 dias não provam nada.

    `meses_civis`: 12 meses exatos, do início à véspera do seu aniversário (2023-03-01 a
    2024-02-29, com o dia bissexto dentro; um fim em 2024-02-28 para esse início não
    fecha 12 meses porque deixa o 29/02 de fora). `semanas`: 364 ou 371 dias
    exatos (52/53 semanas). Qualquer outro comprimento é período incompatível.
    """
    intervalo = _intervalo(fato)
    if intervalo is None:
        return None
    ini, fim = intervalo
    if fim + timedelta(days=1) == _aniversario(ini):
        return "meses_civis"
    if (fim - ini).days + 1 in DIAS_SEMANAS_ANUAIS:
        return "semanas"
    return None


def _dias_anuais(fato: F.Fato) -> tuple[date, date] | None:
    """Intervalo real do fato se for exercício anual comprovado; senão None."""
    return _intervalo(fato) if _calendario_anual(fato) else None


def _anual(fato: F.Fato) -> bool:
    return _calendario_anual(fato) is not None


def _comparavel(atual: F.Fato, anterior: F.Fato) -> bool:
    """Exercícios consecutivos do mesmo calendário, encostados sem lacuna nem sobreposição.

    A adjacência (`fim anterior + 1 dia == início atual`) vale para os dois calendários e
    substitui o deslocamento de datas em um ano, que na virada bissexta aceitava um par
    com um dia descoberto. Par misto (meses civis × semanas) é mudança de calendário.
    """
    cal_a, cal_b = _calendario_anual(atual), _calendario_anual(anterior)
    if cal_a is None or cal_a != cal_b:
        return False
    ini_a, _ = _dias_anuais(atual)
    _, fim_b = _dias_anuais(anterior)
    return fim_b + timedelta(days=1) == ini_a


def _problema_medida(fato: F.Fato, mercado: str, na: frozenset = frozenset()) -> str | None:
    if isinstance(fato.valor, bool) or not isinstance(fato.valor, (int, float)) or not _eh_finito(fato.valor):
        return "número não finito"
    if fato.artefato in na:
        return "período incompatível"
    if mercado == "BR" and not (fato.documento or "").startswith("DFP"):
        return "período incompatível"
    if mercado == "US":
        forma = (fato.documento or "").split(" ", 1)[0]
        if forma not in FORMAS_ANUAIS_SEC:
            return "período incompatível"
    if not _consolidado(fato, mercado):
        return "consolidação não comprovada"
    moeda = "BRL" if mercado == "BR" else "USD"
    if fato.unidade != moeda or _escala(fato, mercado) is None:
        return "unidade incompatível"
    return None


def _consolidado(fato: F.Fato, mercado: str) -> bool:
    loc = fato.localizador or ""
    if mercado == "BR":
        return "_con_" in loc or "consolidado" in loc.lower()
    forma = (fato.documento or "").split(" ", 1)[0]
    return forma in FORMAS_ANUAIS_SEC and "companyfacts" in loc and "us-gaap:" in loc


def _escala(fato: F.Fato, mercado: str) -> str | None:
    if mercado == "US":
        return "UNIDADE" if fato.unidade == "USD" else None
    achado = _ESCALA_CVM.search(fato.localizador or "")
    if not achado:
        return None
    token = achado.group(1)
    return token if token in cvm.ESCALA else None


def _validade(publicado_em: str, em: date) -> dict:
    pub = date.fromisoformat(publicado_em)
    limite = pub + timedelta(days=DIAS_VALIDADE)
    return {
        "regra": "dias_apos_publicacao", "dias": DIAS_VALIDADE, "publicado_em": publicado_em,
        "valido_ate": limite.isoformat(), "vencida": em > limite,
    }


def _num(valor: float) -> str:
    if isinstance(valor, float) and valor == math.trunc(valor) and abs(valor) < 1e15:
        return f"{valor:.0f}"
    return f"{valor:.6g}"


def _lacuna(ind: str, motivo: str, fatos: tuple[F.Fato, ...] = (), validade: dict | None = None) -> dict:
    return {
        "id": ind, "estado": "lacuna", "motivo": motivo, "valor": None, "unidade": UNIDADE,
        "periodo_fiscal": PERIODO_FISCAL, "metodo": None,
        "periodo": _periodo(ind, fatos) if fatos else None,
        "fatos": [f.ref() for f in fatos], "fato_ids": [f.id for f in fatos],
        "entradas_sha": None, "validade": validade, "limitacoes": list(LIMITACOES),
    }


def _calculado(ind: str, valor: float, metodo: str, fatos: tuple[F.Fato, ...], validade: dict, em: date,
               periodo: dict) -> dict:
    ids = [f.id for f in fatos]
    return {
        "id": ind, "estado": "calculado", "motivo": None, "valor": valor, "unidade": UNIDADE,
        "periodo_fiscal": PERIODO_FISCAL, "metodo": metodo, "periodo": periodo,
        "fatos": [f.ref() for f in fatos], "fato_ids": ids,
        "entradas_sha": hash_conteudo({"versao": VERSAO, "operacao": ind, "fatos": ids, "data_base": em.isoformat()}),
        "validade": validade, "limitacoes": list(LIMITACOES),
    }


def _periodo(ind: str, fatos: tuple[F.Fato, ...]) -> dict | None:
    if ind == "crescimento_anual_receita" and len(fatos) == 2:
        anterior, atual = fatos
        return {"inicio": atual.inicio, "fim": atual.fim, "calendario": _calendario_anual(atual),
                "anterior": {"inicio": anterior.inicio, "fim": anterior.fim}}
    if fatos:
        return {"inicio": fatos[0].inicio, "fim": fatos[0].fim, "calendario": _calendario_anual(fatos[0])}
    return None
