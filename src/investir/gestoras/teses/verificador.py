"""Agente 5 — Verificador de evidência, portões da rubrica (1–10) e posição CDA separada (ADR 004 §5.5 e §5.6)."""

from __future__ import annotations

import calendar
import json
import re
import sqlite3
from datetime import date
from typing import Any

from ...radar.base import sem_acento
from ...terminal import evidencia as tev, falsificadores as tfals, lacunas as tlac, leitor as tleitor, modelos as tmod
from ...terminal.modelo import EvidenciaEntrada, Falsificador, Lacuna
from ...teses.evidencia import pagina_do_trecho
from ..catalisadores.modelo import parse_intervalo_texto, parse_intervalos_texto
from ..fontes import registro as freg
from . import banco, entidades
from .modelo import (
    ITENS_RUBRICA,
    CatalisadorCitado,
    ItemRubrica,
    PosicaoDivulgada,
    PropostaTese,
    TeseGestora,
    Trecho,
)

# Sinais de marketing / prestação de contas do fundo sem tese econômica
_MARKETING_RE = re.compile(
    r"(?:o\s+fundo\s+(?:rendeu|entregou|superou|teve\s+retorno|apresentou\s+rentabilidade)|"
    r"rentabilidade\s+(?:do\s+fundo|acumulada|passada)|acima\s+do\s+(?:ibovespa|cdi|benchmark)|"
    r"patrim[oô]nio\s+sob\s+gest[aã]o|capta[cç][aã]o\s+l[ií]quida|agradecemos\s+a\s+confian[cç]a|"
    r"noss[ao]\s+(?:equipe|time|processo\s+de\s+investimento|filosofia\s+de\s+gest[aã]o)|"
    r"destaque\s+(?:positivo|negativo)\s+(?:do\s+m[eê]s|do\s+fundo|da\s+carteira)|"
    r"contribui[cç][aã]o\s+(?:positiva|negativa)|principal\s+(?:detrator|contribuidor)|"
    r"(?:mantemos|aumentamos|reduzimos|encerramos)\s+(?:nossa\s+)?posi[cç][aã]o(?:\s+relevante)?\s+(?:em|na|no))",
    re.I,
)

# Vocabulário de mecanismo econômico real (diferencia tese de marketing ou menção)
_ECONOMIA_RE = re.compile(
    r"\b(?:receita|margem|margens|custo|custos|ebit|ebitda|roic|roe|fluxo\s+de\s+caixa|fcf|capex|"
    r"alavancagem|desalavancagem|d[ií]vida|demanda|oferta|volume|volumes|pre[cç]o|pre[cç]os|tarifa|"
    r"ticket|market\s+share|participa[cç][aã]o\s+de\s+mercado|concorr[eê]ncia|barreira|vantagem\s+competitiva|"
    r"regula[cç][aã]o|concess[aã]o|contrato|contratos|backlog|carteira\s+de\s+pedidos|efici[eê]ncia|"
    r"produtividade|sinergia|sinergias|expans[aã]o|matura[cç][aã]o|capacidade|inadimpl[eê]ncia|"
    r"sinistralidade|spread|valuation|m[uú]ltiplo|ev/ebitda|p/l|tir|taxa\s+interna|retorno\s+impl[ií]cito|"
    r"aloca[cç][aã]o\s+de\s+capital|recompra|recompras|dividendo|dividendos|unit\s+economics|"
    r"poder\s+de\s+precifica[cç][aã]o|escala|ganho\s+de\s+escala|ciclo\s+de\s+pre[cç]os)\b",
    re.I,
)

# Números citados no resumo e nos trechos (suporta PT-BR 1.200,50, sinal Unicode −, moeda e unidades coladas)
_SINAL_UNI_RE = re.compile(r"[−–—]")
_NUM_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9/])(?P<moeda>(?:R\$|US\$|EUR|\$)\s*)?"
    r"(?P<num>[+-]?\d+(?:[.,]\d{3})*(?:[.,]\d+)?|[+-]?\d+(?:[.,]\d+)?)"
    r"\s*(?P<unid>%|percent\b|por\s+cento\b|p\.?p\.?\b|bps\b|x\b|vezes\b|"
    r"bilh[õo]es\b|bilh[ãa]o\b|bi\b|bn\b|"
    r"milh[õo]es\b|milh[ãa]o\b|mi\b|mn\b|"
    r"mil\b|k\b|m\b|b\b)?(?![A-Za-z0-9º°ª])",
    re.I,
)
_PRECISAO_RANK: dict[str, int] = {"ano": 1, "semestre": 2, "trimestre": 3, "mes": 4, "dia": 5}
_AUTORIA_STOP = frozenset({"A", "O", "AS", "OS", "DE", "DA", "DO", "DAS", "DOS", "E", "EM", "POR", "PARA", "GESTORA", "EQUIPE"})

ESQUEMA_SEGUNDA_CHECAGEM: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["veredictos"],
    "properties": {
        "veredictos": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["item", "decisao", "motivo"],
                "properties": {
                    "item": {"type": "string", "enum": list(ITENS_RUBRICA)},
                    "decisao": {"type": "string", "enum": ["sustenta", "nao_sustenta", "ambiguo"]},
                    "motivo": {"type": "string", "maxLength": 400},
                },
            },
        }
    },
}


def _eh_pdf(doc: dict[str, Any], texto: str) -> bool:
    versao = doc.get("versao") or {}
    return versao.get("extracao") == "pypdf" or "[página 1]" in texto


def _normalizar_unidade(raw: str) -> str:
    u = sem_acento((raw or "").strip()).lower()
    if u in ("%", "percent", "por cento"):
        return "pct"
    if u in ("pp", "p.p", "p.p."):
        return "pp"
    if u == "bps":
        return "bps"
    if u in ("x", "vezes"):
        return "x"
    if u in ("bi", "bn", "b", "bilhao", "bilhoes"):
        return "bi"
    if u in ("mi", "mn", "m", "milhao", "milhoes"):
        return "mi"
    if u in ("mil", "k"):
        return "mil"
    return ""


def _parse_valores_num(raw: str) -> list[float]:
    """Interpreta número em formato PT-BR ou EN (incl. milhares 1.200 / 1.200,50 / 1,200.50)."""
    s = raw.strip().lstrip("+")
    neg = s.startswith("-")
    corpo = s[1:] if neg else s
    sinal = -1.0 if neg else 1.0
    if "." in corpo and "," in corpo:
        if corpo.rfind(",") > corpo.rfind("."):
            norm = corpo.replace(".", "").replace(",", ".")
        else:
            norm = corpo.replace(",", "")
        try:
            return [sinal * float(norm)]
        except ValueError:
            return []
    if "." in corpo:
        if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", corpo):
            return [sinal * float(corpo.replace(".", ""))]
        try:
            return [sinal * float(corpo)]
        except ValueError:
            return []
    if "," in corpo:
        out: list[float] = []
        if re.fullmatch(r"\d{1,3}(?:,\d{3})+", corpo):
            out.append(sinal * float(corpo.replace(",", "")))
        try:
            val_dec = sinal * float(corpo.replace(",", "."))
            if val_dec not in out:
                out.append(val_dec)
        except ValueError:
            pass
        return out
    try:
        return [sinal * float(corpo)]
    except ValueError:
        return []


def _extrair_tokens_numericos(texto: str) -> list[tuple[list[float], str, bool]]:
    """Devolve `[(valores_possiveis, unidade_norm, tem_moeda)]` encontrados em `texto`."""
    if not texto:
        return []
    norm_txt = _SINAL_UNI_RE.sub("-", texto)
    out: list[tuple[list[float], str, bool]] = []
    for m in _NUM_TOKEN_RE.finditer(norm_txt):
        raw = m.group("num")
        unid = _normalizar_unidade(m.group("unid") or "")
        tem_moeda = bool((m.group("moeda") or "").strip())
        # Em caso de código como 2T26 / 1S27 / 3Q25 já bloqueado pelo lookbehind/lookahead; ignora "1" de "p. 1"
        if m.start() >= 2 and norm_txt[max(0, m.start() - 4) : m.start()].lower().endswith(("p. ", "p.")):
            continue
        vals = _parse_valores_num(raw)
        if not vals:
            continue
        out.append((vals, unid, tem_moeda))
    return out


def _extrair_numeros_resumo(resumo: str) -> list[tuple[float, str]]:
    """Extrai `(valor, unidade_norm)` do resumo para conferir contra os trechos (Portão 6)."""
    if not resumo:
        return []
    out: list[tuple[float, str]] = []
    for vals, unid, tem_moeda in _extrair_tokens_numericos(resumo):
        val = vals[0]
        # Só isenta anos de calendário soltos (1990..2040) quando NÃO têm moeda nem unidade
        if not unid and not tem_moeda and val.is_integer() and 1990 <= int(val) <= 2040:
            continue
        out.append((val, unid))
    return out


def _escala_fator(unid: str) -> float | None:
    return {"mil": 1e3, "mi": 1e6, "bi": 1e9}.get(unid)


def _numero_no_trecho(trecho: str, valor: float, unidade: str = "") -> bool:
    eh_pct = unidade == "pct"
    norm_trecho = _SINAL_UNI_RE.sub("-", trecho)
    tokens = _extrair_tokens_numericos(norm_trecho)
    fator_alvo = _escala_fator(unidade)

    for vals_t, unid_t, _ in tokens:
        for vt in vals_t:
            if abs(vt - valor) < 1e-6:
                if not unidade:
                    return True
                if unid_t == unidade:
                    return True
                if unidade in ("pct", "pp") and unid_t in ("pct", "pp"):
                    return True
            # Equivalência entre escalas (ex.: 1.200 milhões <-> 1,2 bilhão)
            if fator_alvo is not None:
                fator_t = _escala_fator(unid_t)
                if fator_t is not None and abs(vt * fator_t - valor * fator_alvo) <= max(1.0, abs(valor * fator_alvo) * 1e-4):
                    return True
            # Equivalência percentual decimal (ex.: 0.18 <-> 18%)
            if eh_pct and unid_t == "pct" and abs(vt - valor * 100.0) < 1e-4:
                return True
    if not unidade and tev.contem_numero(norm_trecho, valor, percentual=False):
        return True
    if eh_pct and tev.contem_numero(norm_trecho, valor, percentual=True):
        return True
    return False


def _resumo_numeros_conferem(resumo: str, trechos: list[Trecho]) -> tuple[bool, str]:
    nums = _extrair_numeros_resumo(resumo)
    if not nums:
        return True, ""
    for val, unid in nums:
        if not any(_numero_no_trecho(t.texto, val, unid) for t in trechos):
            suf = {"pct": "%", "x": "x"}.get(unid, f" {unid}" if unid else "")
            return False, f"número {val:g}{suf} citado no resumo não consta nos trechos literais"
    return True, ""


def _entidade_consta_no_texto(ent: entidades.Entidade, nome_citado: str, texto: str) -> bool:
    """Confere se a empresa resolvida (ticker, nome ou nome_citado) aparece no documento."""
    norm_txt = sem_acento(texto)
    candidatos: list[str] = []
    for tk in ent.tickers:
        if tk and len(tk) >= 2:
            candidatos.append(sem_acento(tk))
    for nm in (nome_citado, ent.nome):
        n = entidades.normalizar_nome(nm)
        if n and len(n) >= 2:
            candidatos.append(n)
        s = sem_acento(nm).strip()
        if s and len(s) >= 2:
            candidatos.append(s)
    for cand in dict.fromkeys(candidatos):
        if re.search(rf"(?<![A-Z0-9]){re.escape(cand)}(?![A-Z0-9])", norm_txt):
            return True
    return False


def _autoria_consta_em(autoria: str, alvo_texto: str) -> bool:
    tokens = [t for t in re.findall(r"[A-Z0-9]{3,}", sem_acento(autoria)) if t not in _AUTORIA_STOP]
    if not tokens:
        return True
    alvo_norm = sem_acento(alvo_texto)
    return any(re.search(rf"(?<![A-Z0-9]){re.escape(tok)}(?![A-Z0-9])", alvo_norm) for tok in tokens)


def _parece_marketing(proposta: PropostaTese, itens: list[ItemRubrica]) -> bool:
    if proposta.eh_marketing:
        return True
    trechos = " ".join(t.texto for it in itens if it.origem == "gestora" for t in it.trechos)
    if not trechos.strip():
        return False
    tem_mkt = bool(_MARKETING_RE.search(trechos))
    tem_econ = bool(_ECONOMIA_RE.search(trechos))
    return tem_mkt and not tem_econ


def _fonte_evidencia(doc: dict[str, Any]) -> str:
    if doc.get("classe") == "entrevista" and doc.get("fonte_terceiro"):
        return "imprensa"
    return "gestora"


def pre_validar(
    c: sqlite3.Connection,
    *,
    doc: dict[str, Any],
    texto: str,
    proposta: PropostaTese,
    dic: entidades.Dicionario,
    fonte_permitida: bool = True,
) -> dict[str, Any]:
    """Aplica os portões 1 a 8 da ADR 004 §5.5 em ordem estrita (o primeiro que falha decide)."""
    versao = doc.get("versao") or {}
    classe = doc.get("classe")
    data_ref = versao.get("data_referencia") or doc.get("data_referencia")
    data_origem = versao.get("data_origem") or doc.get("data_origem") or "desconhecida"
    eh_pdf = _eh_pdf(doc, texto)
    ressalvas: list[str] = []

    # Portão 1: classe primária ou entrevista com permissão; notícia nunca
    if classe not in ("primaria", "entrevista") or not fonte_permitida:
        return {
            "ok": False,
            "classificacao": "rejeitada",
            "motivo": "fonte_noticia",
            "detalhe": f"documento de classe '{classe}' ou sem permissão de leitura não gera tese",
            "empresa": None,
        }
    if not (doc.get("url") and str(doc.get("url")).startswith(("http://", "https://"))):
        return {
            "ok": False,
            "classificacao": "rejeitada",
            "motivo": "esquema_invalido",
            "detalhe": "documento sem URL de origem válida",
            "empresa": None,
        }
    if classe == "entrevista":
        ressalvas.append("entrevista")

    # Portão 2: data real conhecida
    if not data_ref or data_origem == "desconhecida":
        return {
            "ok": False,
            "classificacao": "rejeitada",
            "motivo": "sem_data",
            "detalhe": "documento com data de origem desconhecida",
            "empresa": None,
        }
    data_prec = versao.get("data_precisao") or doc.get("data_precisao") or "dia"
    if data_prec != "dia":
        ressalvas.append(f"data_precisao:{data_prec}")

    # Portão 3: empresa resolvida para entidade única (ou nao_listada) e presente no texto
    ctx_ent = " ".join(t.texto for it in proposta.itens for t in it.trechos)[:1000]
    res_tk = entidades.resolver(proposta.ticker, dic, contexto=ctx_ent) if proposta.ticker else None
    res_nm = entidades.resolver(proposta.nome_citado, dic, contexto=ctx_ent)
    if (
        res_tk is not None
        and res_tk.entidade is not None
        and res_nm.entidade is not None
        and res_tk.entidade.id != res_nm.entidade.id
    ):
        return {
            "ok": False,
            "classificacao": "rejeitada",
            "motivo": "empresa_nao_resolvida",
            "detalhe": f"divergência entre ticker '{proposta.ticker}' ({res_tk.entidade.id}) e nome '{proposta.nome_citado}' ({res_nm.entidade.id})",
            "empresa": None,
        }
    res_ent = res_tk if (res_tk is not None and res_tk.estado != "desconhecida") else res_nm
    if res_ent.estado == "ambigua":
        cands = ", ".join(f"{e.nome} ({e.id})" for e in res_ent.candidatas)
        tlac.registrar(
            c,
            Lacuna(
                sujeito=f"doc:{doc['id']}",
                pergunta=f"Desambiguar empresa '{proposta.nome_citado}' na proposta do documento {doc['id']}",
                por_que_importa=f"Candidatas encontradas: {cands}. Sem desambiguação a tese não é atribuída.",
                fonte_candidata="gestora",
            ),
            "gestoras.verificador",
        )
        return {
            "ok": False,
            "classificacao": "rejeitada",
            "motivo": "empresa_nao_resolvida",
            "detalhe": f"empresa ambígua entre: {cands}",
            "empresa": None,
        }
    if res_ent.estado == "desconhecida" or res_ent.entidade is None:
        return {
            "ok": False,
            "classificacao": "rejeitada",
            "motivo": "empresa_nao_resolvida",
            "detalhe": f"não foi possível resolver '{proposta.nome_citado}'",
            "empresa": None,
        }
    ent = res_ent.entidade

    # Verificação de autoria (default 'a gestora' quando carta não é assinada)
    autoria_doc = (doc.get("autoria") or "").strip()
    autoria = (proposta.autoria or autoria_doc or "a gestora").strip()
    if not autoria:
        return {
            "ok": False,
            "classificacao": "rejeitada",
            "motivo": "sem_autoria",
            "detalhe": "autoria ausente",
            "empresa": ent.id,
        }
    autoria_trecho_validado: Trecho | None = None
    if proposta.autoria_trecho is not None:
        atxt = proposta.autoria_trecho.texto.strip()
        if not tev.conferir_trecho(atxt, texto):
            return {
                "ok": False,
                "classificacao": "rejeitada",
                "motivo": "trecho_nao_confere",
                "detalhe": f"trecho de autoria não encontrado literalmente no documento: {atxt[:120]}",
                "empresa": ent.id,
            }
        if tleitor.contexto_suspeito(atxt, texto):
            return {
                "ok": False,
                "classificacao": "rejeitada",
                "motivo": "injecao_suspeita",
                "detalhe": "trecho de autoria em contexto com instrução dirigida ao modelo",
                "empresa": ent.id,
            }
        apg = pagina_do_trecho(atxt, texto)
        if eh_pdf and apg is None:
            return {
                "ok": False,
                "classificacao": "rejeitada",
                "motivo": "trecho_nao_confere",
                "detalhe": "trecho de autoria sem página identificável no PDF",
                "empresa": ent.id,
            }
        if proposta.autoria and proposta.autoria.strip().lower() != "a gestora" and not _autoria_consta_em(proposta.autoria, atxt):
            autoria = autoria_doc or "a gestora"
            ressalvas.append("autoria_nao_conferida")
        elif len(atxt) >= 20:
            autoria_trecho_validado = Trecho(texto=atxt, pagina=apg)
    elif proposta.autoria and proposta.autoria.strip().lower() != "a gestora" and proposta.autoria.strip() != autoria_doc:
        if not _autoria_consta_em(proposta.autoria, texto):
            autoria = autoria_doc or "a gestora"
            ressalvas.append("autoria_nao_conferida")

    # Portões 4, 5 e 6 em todos os itens da rubrica
    propostos_por_item = {it.item: it for it in proposta.itens}
    itens_validados: list[ItemRubrica] = []
    for nome_item in ITENS_RUBRICA:
        pi = propostos_por_item.get(nome_item)
        if pi is None or pi.origem != "gestora":
            itens_validados.append(ItemRubrica(item=nome_item, origem="ausente"))
            continue
        if not pi.trechos:
            return {
                "ok": False,
                "classificacao": "rejeitada",
                "motivo": "trecho_nao_confere",
                "detalhe": f"item '{nome_item}' atribuído à gestora sem trecho literal",
                "empresa": ent.id,
            }
        trechos_ok: list[Trecho] = []
        for tr in pi.trechos:
            ttxt = tr.texto.strip()
            if len(ttxt) < 20:
                return {
                    "ok": False,
                    "classificacao": "rejeitada",
                    "motivo": "trecho_nao_confere",
                    "detalhe": f"trecho curto demais (<20 chars) no item '{nome_item}': {ttxt!r}",
                    "empresa": ent.id,
                }
            # Portão 4: trecho literal exato + página em PDF
            if not tev.conferir_trecho(ttxt, texto):
                return {
                    "ok": False,
                    "classificacao": "rejeitada",
                    "motivo": "trecho_nao_confere",
                    "detalhe": f"trecho do item '{nome_item}' não encontrado literalmente no documento: {ttxt[:140]}",
                    "empresa": ent.id,
                }
            pg = pagina_do_trecho(ttxt, texto)
            if eh_pdf and pg is None:
                return {
                    "ok": False,
                    "classificacao": "rejeitada",
                    "motivo": "trecho_nao_confere",
                    "detalhe": f"página não localizada no PDF para o item '{nome_item}'",
                    "empresa": ent.id,
                }
            # Portão 5: contexto suspeito de prompt injection
            if tleitor.contexto_suspeito(ttxt, texto):
                return {
                    "ok": False,
                    "classificacao": "rejeitada",
                    "motivo": "injecao_suspeita",
                    "detalhe": f"instrução dirigida ao modelo detectada no contexto do item '{nome_item}'",
                    "empresa": ent.id,
                }
            trechos_ok.append(Trecho(texto=ttxt, pagina=pg))

        # Portão 6: número citado no resumo precisa constar nos trechos (senão o item volta a ausente)
        ok_num, mot_num = _resumo_numeros_conferem(pi.resumo, trechos_ok)
        if not ok_num:
            ressalvas.append(f"numero_nao_conferido:{nome_item}")
            itens_validados.append(ItemRubrica(item=nome_item, origem="ausente"))
            continue

        itens_validados.append(
            ItemRubrica(
                item=nome_item,
                origem="gestora",
                resumo=pi.resumo.strip(),
                trechos=trechos_ok,
            )
        )

    # Portões 4 e 5 nos catalisadores citados + conferência de datas (nunca inventa data!)
    cats_validados: list[CatalisadorCitado] = []
    for pc in proposta.catalisadores:
        ctxt = pc.trecho.texto.strip()
        if len(ctxt) < 20 or not tev.conferir_trecho(ctxt, texto):
            return {
                "ok": False,
                "classificacao": "rejeitada",
                "motivo": "trecho_nao_confere",
                "detalhe": f"trecho do catalisador '{pc.descricao[:80]}' não encontrado literalmente no documento",
                "empresa": ent.id,
            }
        cpg = pagina_do_trecho(ctxt, texto)
        if eh_pdf and cpg is None:
            return {
                "ok": False,
                "classificacao": "rejeitada",
                "motivo": "trecho_nao_confere",
                "detalhe": f"página não localizada no PDF para o catalisador '{pc.descricao[:80]}'",
                "empresa": ent.id,
            }
        if tleitor.contexto_suspeito(ctxt, texto):
            return {
                "ok": False,
                "classificacao": "rejeitada",
                "motivo": "injecao_suspeita",
                "detalhe": f"contexto suspeito no catalisador '{pc.descricao[:80]}'",
                "empresa": ent.id,
            }
        # Confere se a data e precisão propostas existem literalmente no trecho (nunca fabrica dia/precisão!)
        intervalos_trecho = parse_intervalos_texto(ctxt)
        d_ini: date | None = None
        d_fim: date | None = None
        prec = None
        if pc.data_inicio and pc.data_fim and pc.precisao:
            if intervalos_trecho:
                try:
                    p_ini = date.fromisoformat(pc.data_inicio[:10])
                    p_fim = date.fromisoformat(pc.data_fim[:10])
                    p_prec = pc.precisao
                except ValueError:
                    p_ini = p_fim = None
                    p_prec = None
                if p_ini is not None and p_fim is not None and p_fim >= p_ini and (p_ini, p_fim, p_prec) in intervalos_trecho:
                    d_ini, d_fim, prec = p_ini, p_fim, p_prec
                else:
                    # Verifica intervalo composto entre duas expressões do trecho (sem aumentar precisão!)
                    composto = (
                        p_ini is not None
                        and p_fim is not None
                        and p_fim >= p_ini
                        and any(a == p_ini and _PRECISAO_RANK.get(p_prec or "", 99) <= _PRECISAO_RANK.get(pr, 0) for a, _, pr in intervalos_trecho)
                        and any(b == p_fim and _PRECISAO_RANK.get(p_prec or "", 99) <= _PRECISAO_RANK.get(pr, 0) for _, b, pr in intervalos_trecho)
                    )
                    if composto:
                        d_ini, d_fim, prec = p_ini, p_fim, p_prec
                    else:
                        # Substitui por intervalo literal do trecho (preferindo o do mesmo ano proposto, se houver)
                        escolhido = next(
                            (iv for iv in intervalos_trecho if p_ini is not None and iv[0].year == p_ini.year),
                            intervalos_trecho[-1],
                        )
                        d_ini, d_fim, prec = escolhido
                        ressalvas.append("catalisador_data_ajustada_ao_trecho")
            else:
                # Leitor inventou data que não consta no trecho -> remove data e registra ressalva
                ressalvas.append("catalisador_data_removida_sem_trecho")
        elif intervalos_trecho:
            d_ini, d_fim, prec = intervalos_trecho[-1]

        cats_validados.append(
            CatalisadorCitado(
                descricao=pc.descricao,
                data_inicio=d_ini,
                data_fim=d_fim,
                precisao=prec,
                trecho=Trecho(texto=ctxt, pagina=cpg),
                impacto=pc.impacto.strip(),
                medida=pc.medida,
            )
        )

    # Confere se a empresa resolvida realmente consta no texto do documento (após Portão 4 verificar literalidade)
    if any(it.origem == "gestora" for it in itens_validados) and not _entidade_consta_no_texto(ent, proposta.nome_citado, texto):
        return {
            "ok": False,
            "classificacao": "rejeitada",
            "motivo": "empresa_nao_resolvida",
            "detalhe": f"empresa '{proposta.nome_citado}' ({ent.id}) não consta no texto do documento",
            "empresa": None,
        }

    # Portão 8 (marketing): verifica antes de cair em menção simples para classificar marketing com precisão
    if _parece_marketing(proposta, itens_validados):
        return {
            "ok": False,
            "classificacao": "rejeitada",
            "motivo": "marketing",
            "detalhe": "trechos tratam apenas de rentabilidade/fundo/posição sem mecanismo econômico",
            "empresa": ent.id,
        }

    # Portão 7: exige mecanismo de origem 'gestora' + ao menos 1 outro item 'gestora' para tese
    por_item = {i.item: i for i in itens_validados}
    n_gestora = sum(1 for i in itens_validados if i.origem == "gestora")
    if por_item["mecanismo"].origem != "gestora":
        motivo = "mencao_simples" if n_gestora == 0 else "sem_mecanismo"
        return {
            "ok": False,
            "classificacao": "mencao",
            "motivo": motivo,
            "detalhe": "empresa citada sem mecanismo econômico atribuído à gestora",
            "empresa": ent.id,
        }
    if n_gestora < 2:
        return {
            "ok": False,
            "classificacao": "mencao",
            "motivo": "mencao_simples",
            "detalhe": "apenas um item preenchido pela gestora (tese parcial exige mecanismo + outro item)",
            "empresa": ent.id,
        }

    return {
        "ok": True,
        "entidade": ent,
        "resolucao": res_ent.estado,
        "itens": itens_validados,
        "catalisadores": cats_validados,
        "autoria": autoria,
        "autoria_trecho": autoria_trecho_validado,
        "ressalvas": ressalvas,
    }


def _fim_competencia_cda(periodo: str) -> tuple[str, date] | None:
    s = re.sub(r"\D", "", periodo or "")
    if len(s) != 6:
        return None
    ano, mes = int(s[:4]), int(s[4:6])
    if not (1990 <= ano <= 2045 and 1 <= mes <= 12):
        return None
    return f"{ano:04d}-{mes:02d}", date(ano, mes, calendar.monthrange(ano, mes)[1])


def posicao_cda(
    cr: sqlite3.Connection | None,
    *,
    gestora_slug: str,
    ticker: str | None,
    data_documento: date,
    reg: freg.Registro | None = None,
) -> tuple[PosicaoDivulgada | None, str | None]:
    """Busca posição divulgada na CDA em competência anterior à `data_documento` com defasagem explícita (ADR 004 §5.6)."""
    if cr is None:
        return None, "radar.sqlite indisponível"
    if not ticker:
        return None, "entidade sem ticker B3 para cruzar CDA"
    try:
        reg_ativo = reg or freg.carregar()
    except Exception:
        return None, "registro de gestoras indisponível"
    nomes_radar: list[str] = []
    for g in reg_ativo.gestoras:
        if g.slug == gestora_slug:
            nomes_radar = list(g.nomes_radar)
            break
    if not nomes_radar:
        return None, f"gestora '{gestora_slug}' sem mapeamento CDA em nomes_radar"

    tk = ticker.upper()
    for nome in nomes_radar:
        fonte = f"cda:{nome}"
        try:
            periodos_raw = [
                r["periodo"]
                for r in cr.execute(
                    "SELECT DISTINCT periodo FROM carteiras WHERE fonte = ? ORDER BY periodo ASC", (fonte,)
                ).fetchall()
            ]
        except sqlite3.OperationalError:
            continue
        validos = []
        for p in periodos_raw:
            parsed = _fim_competencia_cda(p)
            if parsed and parsed[1] < data_documento:
                validos.append((p, parsed[0], parsed[1]))
        if not validos:
            continue
        p_atual, comp_iso, fim_comp = validos[-1]
        row = cr.execute(
            "SELECT peso, quantidade FROM carteiras WHERE fonte = ? AND periodo = ? AND ativo = ?",
            (fonte, p_atual, tk),
        ).fetchone()
        if row is None:
            return None, f"papel {tk} ausente na {fonte} ({comp_iso}) — sem posição ou em sigilo (CONFID)"

        # Busca data de coleta no radar (ou usa fim_comp + 1 dia se tabela coletas estiver vazia)
        coletada_em = fim_comp
        try:
            r_col = cr.execute(
                "SELECT MAX(ts) AS ts FROM coletas WHERE fonte LIKE '%cda%' AND status = 'ok'"
            ).fetchone()
            if r_col and r_col["ts"]:
                coletada_em = date.fromisoformat(str(r_col["ts"])[:10])
        except sqlite3.OperationalError:
            pass

        variacao = "sem_comparacao"
        if len(validos) >= 2:
            p_ant = validos[-2][0]
            r_ant = cr.execute(
                "SELECT peso, quantidade FROM carteiras WHERE fonte = ? AND periodo = ? AND ativo = ?",
                (fonte, p_ant, tk),
            ).fetchone()
            if r_ant is None:
                variacao = "nova"
            else:
                qa, qb = float(r_ant["quantidade"] or 0.0), float(row["quantidade"] or 0.0)
                if qb <= 0:
                    variacao = "zerou"
                elif qa <= 0:
                    variacao = "nova"
                else:
                    rel = qb / qa - 1.0
                    if rel >= 0.1:
                        variacao = "aumentou"
                    elif rel <= -0.1:
                        variacao = "reduziu"
                    else:
                        variacao = "estavel"

        return (
            PosicaoDivulgada(
                fonte=fonte,
                competencia=comp_iso,
                coletada_em=coletada_em,
                peso=float(row["peso"]) if row["peso"] is not None else None,
                quantidade=float(row["quantidade"]) if row["quantidade"] is not None else None,
                defasagem_dias=(data_documento - fim_comp).days,
                variacao=variacao,
            ),
            None,
        )

    return None, f"nenhuma carteira CDA anterior a {data_documento.isoformat()} para {gestora_slug}"


def _segunda_checagem_llm(
    c: sqlite3.Connection,
    *,
    itens: list[ItemRubrica],
    conta: tmod.Conta | None,
    exe: tmod.Executor | None,
    empresa: str = "",
    lado: str = "",
) -> tuple[list[ItemRubrica], list[str], int | None]:
    """Portão 9 (opcional com modelo): 'o trecho sustenta o resumo?' → sustenta | nao_sustenta | ambiguo."""
    if exe is None or conta is None:
        return itens, [], None
    alvos = [
        {
            "item": it.item,
            "resumo": it.resumo,
            "trechos": [t.texto for t in it.trechos],
        }
        for it in itens
        if it.origem == "gestora"
    ]
    if not alvos:
        return itens, [], None
    pacote_txt = json.dumps({"empresa": empresa, "lado": lado, "itens": alvos}, ensure_ascii=False)
    prompt = (
        f"{tmod.DIRETIVA}\n\n"
        "Você é o VERIFICADOR DE EVIDÊNCIA. Para cada item abaixo, compare `resumo` com os `trechos` literais.\n"
        "Responda `sustenta` apenas se os trechos comprovam o resumo sem extrapolação; `nao_sustenta` se o resumo "
        "afirma algo que não está nos trechos; `ambiguo` se o apoio é parcial ou implícito.\n\n"
        f"{tmod.embrulhar(pacote_txt, tmod.sha(pacote_txt)[:16], 'gestoras.verificador')}\n"
    )
    resp, reg = tmod.chamar(c, None, "gestoras.verificador", prompt, ESQUEMA_SEGUNDA_CHECAGEM, conta, exe)
    if not reg:
        return itens, ["segunda_checagem_indisponivel"], None
    ok = isinstance(resp, dict) and isinstance(resp.get("veredictos"), list)
    cid = tmod.gravar_chamada(c, reg, ok)
    if not ok or not resp:
        return itens, ["segunda_checagem_falhou"], cid

    decisoes = {v["item"]: v for v in resp["veredictos"] if isinstance(v, dict) and "item" in v}
    novos: list[ItemRubrica] = []
    ressalvas: list[str] = []
    for it in itens:
        if it.origem != "gestora" or it.item not in decisoes:
            novos.append(it)
            continue
        dec = decisoes[it.item].get("decisao")
        if dec == "nao_sustenta":
            novos.append(ItemRubrica(item=it.item, origem="ausente"))
            ressalvas.append(f"nao_sustentado:{it.item}")
        elif dec == "ambiguo":
            novos.append(it)
            ressalvas.append(f"ambiguo:{it.item}")
        else:
            novos.append(it)
    return novos, ressalvas, cid


def avaliar_final(
    c: sqlite3.Connection,
    *,
    doc: dict[str, Any],
    proposta: PropostaTese,
    pre: dict[str, Any],
    analise: dict[str, Any],
    parecer: dict[str, Any] | None,
    cp: sqlite3.Connection | None = None,
    cr: sqlite3.Connection | None = None,
    conta: tmod.Conta | None = None,
    exe_verificador: tmod.Executor | None = None,
    reg: freg.Registro | None = None,
) -> dict[str, Any]:
    """Executa Portões 9 e 10, registra `evidencias` e prepara `TeseGestora` ou rejeição (sem gravar `gt_*`)."""
    banco.preparar(c)
    versao = doc.get("versao") or {}
    sha = versao.get("sha256") or doc.get("sha256") or ""
    ent: entidades.Entidade = pre["entidade"]
    data_ref_str = versao.get("data_referencia") or doc.get("data_referencia")
    data_doc = date.fromisoformat(str(data_ref_str)[:10])
    data_pub_str = doc.get("data_publicacao")
    data_pub = date.fromisoformat(str(data_pub_str)[:10]) if data_pub_str else data_doc
    if data_pub < data_doc:
        data_pub = data_doc
    data_origem = versao.get("data_origem") or doc.get("data_origem") or "rotulo_pagina"
    data_prec = versao.get("data_precisao") or doc.get("data_precisao") or "dia"
    fonte_ev = _fonte_evidencia(doc)

    # Portão 9: segunda checagem opcional com modelo
    itens, ressalvas_v2, chamada_verif = _segunda_checagem_llm(
        c, itens=pre["itens"], conta=conta, exe=exe_verificador, empresa=ent.nome, lado=proposta.lado
    )
    ressalvas = list(pre["ressalvas"]) + ressalvas_v2
    if parecer and parecer.get("independencia") == "mesma_familia":
        ressalvas.append("independencia:mesma_familia")

    # Re-checa Portão 7 após eventual reversão no Portão 9
    por_item = {i.item: i for i in itens}
    n_gestora = sum(1 for i in itens if i.origem == "gestora")
    if por_item["mecanismo"].origem != "gestora" or n_gestora < 2:
        motivo = "sem_mecanismo" if por_item["mecanismo"].origem != "gestora" else "mencao_simples"
        return {
            "classificacao": "mencao",
            "motivo": motivo,
            "detalhe": "após segunda verificação, itens da gestora insuficientes para sustentar tese",
            "empresa": ent.id,
            "nome_citado": proposta.nome_citado,
            "chamada": chamada_verif,
        }

    # Registra evidências literais em `terminal.sqlite:evidencias` para cada trecho conferido
    def _reg_ev(tr: Trecho) -> str:
        loc = f"p. {tr.pagina}" if tr.pagina is not None else "texto"
        ev = tev.registrar(
            c,
            EvidenciaEntrada(
                fonte=fonte_ev,
                sha256=sha,
                localizador=loc,
                publicado_em=data_pub,
                as_of=data_doc,
                trecho=tr.texto,
            ),
            c_pesq=cp,
            offline=False,
        )
        if not ev.trecho_conferido:
            raise ValueError(f"evidência não conferida ao persistir: {tr.texto[:80]}")
        return ev.id

    itens_finais: list[ItemRubrica] = []
    hipoteses_ids = list(analise.get("afirmacoes_ids") or [])
    afs_valuation = [a["id"] for a in analise.get("afirmacoes") or [] if a.get("corte") == "triagem"]

    for it in itens:
        if it.origem == "gestora":
            evs = [_reg_ev(t) for t in it.trechos]
            itens_finais.append(it.model_copy(update={"evidencias": evs}))
        elif it.item == "valuation" and afs_valuation:
            itens_finais.append(
                ItemRubrica(
                    item="valuation",
                    origem="propria",
                    resumo="Estimativa de preço implícito do analista independente (hipótese própria).",
                    afirmacoes=afs_valuation,
                )
            )
        else:
            itens_finais.append(it)

    cats_validados: list[CatalisadorCitado] = pre["catalisadores"]
    for cat in cats_validados:
        _reg_ev(cat.trecho)
    if pre.get("autoria_trecho") is not None:
        _reg_ev(pre["autoria_trecho"])

    ticker_principal = ent.tickers[0] if ent.tickers else (proposta.ticker.upper() if proposta.ticker else None)
    pos_cda, motivo_sem_cda = posicao_cda(
        cr, gestora_slug=doc["gestora"], ticker=ticker_principal, data_documento=data_doc, reg=reg
    )
    if pos_cda is None and motivo_sem_cda:
        ressalvas.append(f"cda:{motivo_sem_cda}")

    tese = TeseGestora(
        gestora=doc["gestora"],
        empresa=ent.id,
        ticker=ticker_principal,
        nome_citado=proposta.nome_citado,
        lado=proposta.lado,
        documento=doc["id"],
        artefato_sha256=sha,
        url=doc["url"],
        data_documento=data_doc,
        data_origem=data_origem,
        data_precisao=data_prec,
        classe_documento=doc["classe"],
        autoria=pre["autoria"],
        autoria_trecho=pre["autoria_trecho"],
        itens=itens_finais,
        catalisadores=cats_validados,
        posicao=pos_cda,
        hipoteses_proprias=hipoteses_ids,
    )

    tid = banco.tese_id(tese.gestora, tese.empresa, tese.lado)
    if banco.existe_hash(c, tid, tese.hash()):
        return {
            "classificacao": "rejeitada",
            "motivo": "duplicada",
            "detalhe": f"versão idêntica já registrada em {tid}",
            "empresa": ent.id,
            "nome_citado": proposta.nome_citado,
            "tese": tid,
            "chamada": chamada_verif,
        }

    tem_cat_com_data = any(cat.tem_data for cat in tese.catalisadores)
    estado = "tese_completa" if (tese.qualidade() == 7 and tem_cat_com_data) else "tese_parcial"
    if tese.qualidade() == 7 and not tem_cat_com_data:
        ressalvas.append("catalisador_sem_data")

    return {
        "classificacao": estado,
        "tese_obj": tese,
        "tese": tid,
        "entidade": ent,
        "proposta": proposta,
        "ressalvas": ressalvas,
        "tem_cat_com_data": tem_cat_com_data,
        "chamada": chamada_verif,
    }


def persistir_avaliacao(
    c: sqlite3.Connection,
    *,
    leitura: int,
    doc: dict[str, Any],
    avaliacao: dict[str, Any],
    parecer_id: int | None = None,
    cp: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Persiste `gt_teses_versoes` ou `gt_rejeicoes` + `lacunas`, `falsificadores` e `gc_catalisadores`."""
    cls = avaliacao["classificacao"]
    if cls not in ("tese_completa", "tese_parcial"):
        banco.registrar_rejeicao(
            c,
            leitura=leitura,
            gestora=doc["gestora"],
            documento=doc["id"],
            empresa=avaliacao.get("empresa"),
            nome_citado=avaliacao.get("nome_citado"),
            motivo=avaliacao["motivo"],
            detalhe=avaliacao.get("detalhe") or "",
        )
        return {
            "classificacao": cls,
            "motivo": avaliacao["motivo"],
            "detalhe": avaliacao.get("detalhe") or "",
            "tese": avaliacao.get("tese"),
            "chamada": avaliacao.get("chamada"),
        }

    tese: TeseGestora = avaliacao["tese_obj"]
    ent: entidades.Entidade = avaliacao["entidade"]
    proposta: PropostaTese = avaliacao["proposta"]
    ressalvas: list[str] = avaliacao["ressalvas"]
    tid, versao_n = banco.gravar_versao(
        c,
        tese,
        leitura=leitura,
        estado=cls,
        parecer=parecer_id,
        ressalvas=ressalvas,
    )

    suj_tese = f"gt:{tid}"
    for it in tese.itens:
        if it.origem != "gestora":
            tlac.registrar(
                c,
                Lacuna(
                    sujeito=suj_tese,
                    pergunta=f"Item '{it.item}' da rubrica ausente na tese de {tese.gestora} sobre {tese.nome_citado}",
                    por_que_importa="A gestora não tratou este item no documento citado.",
                    fonte_candidata="gestora",
                ),
                "gestoras.verificador",
            )

    for cat in tese.catalisadores:
        if not cat.tem_data:
            tlac.registrar(
                c,
                Lacuna(
                    sujeito=suj_tese,
                    pergunta=f"Qual a data ou intervalo previsto para o catalisador '{cat.descricao}'?",
                    por_que_importa="A gestora citou o catalisador sem data nem intervalo; não entrou no calendário.",
                    fonte_candidata="ri",
                ),
                "gestoras.verificador",
            )

    fals_ids: list[str] = []
    emissor_f = ent.id.removeprefix("empresa:") if ent.id.startswith(("empresa:cvm:", "empresa:sec:")) else None
    item_fals = next((it for it in tese.itens if it.item == "falsificadores" and it.origem == "gestora"), None)
    trechos_fals = item_fals.trechos if item_fals is not None else []
    for fm in proposta.falsificadores_medidos:
        if not trechos_fals:
            continue
        lim = float(fm.medida.limiar)
        conferido = any(
            _numero_no_trecho(tr.texto, lim, "") or _numero_no_trecho(tr.texto, lim, "pct")
            for tr in trechos_fals
        )
        if not conferido:
            continue
        fid = tfals.registrar(
            c,
            Falsificador(
                sujeito=suj_tese,
                descricao=fm.descricao,
                medida=fm.medida,
                ticker=tese.ticker,
                emissor=emissor_f,
                checar_ate=fm.checar_ate,
            ),
            autor="gestoras.verificador",
        )
        fals_ids.append(fid)

    cats_registrados: list[str] = []
    if avaliacao["tem_cat_com_data"]:
        from ..catalisadores import fontes as cfontes

        cats_registrados = cfontes.da_tese(c, tid, versao_n, cp=cp)

    return {
        "classificacao": cls,
        "tese": tid,
        "versao": versao_n,
        "qualidade": tese.qualidade(),
        "ressalvas": ressalvas,
        "falsificadores": fals_ids,
        "catalisadores_registrados": cats_registrados,
        "chamada": avaliacao.get("chamada"),
    }


def finalizar_e_gravar(
    c: sqlite3.Connection,
    *,
    leitura: int,
    doc: dict[str, Any],
    proposta: PropostaTese,
    pre: dict[str, Any],
    analise: dict[str, Any],
    parecer: dict[str, Any] | None,
    cp: sqlite3.Connection | None = None,
    cr: sqlite3.Connection | None = None,
    conta: tmod.Conta | None = None,
    exe_verificador: tmod.Executor | None = None,
    reg: freg.Registro | None = None,
) -> dict[str, Any]:
    """Atalho que executa `avaliar_final` e persiste com `persistir_avaliacao`."""
    av = avaliar_final(
        c,
        doc=doc,
        proposta=proposta,
        pre=pre,
        analise=analise,
        parecer=parecer,
        cp=cp,
        cr=cr,
        conta=conta,
        exe_verificador=exe_verificador,
        reg=reg,
    )
    return persistir_avaliacao(
        c,
        leitura=leitura,
        doc=doc,
        avaliacao=av,
        parecer_id=parecer["parecer_id"] if parecer else None,
        cp=cp,
    )
