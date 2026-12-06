"""Trechos das cartas de gestoras, por empresa, levados ao Radar.

A frente de gestoras baixa as cartas (gestoras/fontes.sqlite) e a triagem determinística acha em que
parágrafo cada empresa aparece (terminal.sqlite, tabela gt_mencoes, com página e trecho literal).
Aqui esses parágrafos viram itens `carta` no radar.sqlite, um por carta e empresa, com o texto que o
gestor escreveu. Sem LLM: só seleção por regra (parágrafo com argumento, não tabela nem aviso legal).

Somente leitura em terminal.sqlite, gestoras/fontes.sqlite, pesquisa.sqlite e mercado.sqlite.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from importlib.resources import files
from pathlib import Path
from typing import Any

from .. import config
from .base import COM_NOVIDADES, ERRO, SEM_NOVIDADES, Item, gravar

ORIGEM = "gestoras.trechos"
MIN_CARACTERES = 220
MAX_POR_CARTA = 2
JANELA_DIAS = 200

# Parágrafos que não dizem nada sobre a empresa: avisos legais, tabelas de atribuição, rodapés.
_RUIDO = re.compile(
    r"rentabilidade passada|não (?:é|representa) garantia|fundo garantidor|leia o (?:prospecto|regulamento)|"
    r"lâmina de informações|não constitui (?:oferta|recomendação)|disclaimer|ouvidoria|cnpj[:\s]|"
    r"material (?:de divulgação|meramente informativo)|supervisão e fiscalização|www\.|@",
    re.IGNORECASE,
)


# Índices e nomes que casam com palavras comuns: a triagem resolve, mas quase nunca é a empresa.
# "B3" também é o ticker que mercado.emissores dá à Plascar.
_TICKERS_FORA = re.compile(r"^(IBOV|IBXX|IBXL|SMLL|IDIV|IFIX|BOVA|IVVB|B3$)")
# Razões sociais que são palavras comuns: "hub Sudeste" virava SUDESTE S.A. (OPSE3), "fica" e "viver"
# viravam incorporadoras. Só contam com a razão social completa ou outro apelido.
_NOMES_FORA = {"b3", "bolsa", "ibovespa", "sudeste", "nordeste", "sul", "norte", "fica", "viver", "plascar",
               "mercado", "brasil", "energia", "capital"}
# Outra empresa com pelo menos esta proporção de menções nas páginas vizinhas é o assunto da seção:
# a Petrobras citada como cliente na seção da OceanPact não vira trecho da Petrobras.
DOMINANCIA = 1.5


def ocorrencias(nome: str, trecho: str) -> list[re.Match]:
    """Citações do nome que contam: fora crédito de gráfico ("Fonte: HIX e BTG") e linha de tabela
    ("Compass -0,2%"), que não dizem nada sobre a empresa."""
    nome = (nome or "").strip()
    if not nome:
        return []
    out = []
    for m in re.finditer(r"(?<!\w)" + re.escape(nome) + r"(?!\w)", trecho or ""):
        if _FONTE.search(trecho[max(0, m.start() - 40):m.start()]) or _NUMERO_DE_TABELA.match(trecho, m.end()):
            continue
        out.append(m)
    return out


_FONTE = re.compile(r"\bFontes?:")
# "Compass -0,2%" (tabela) e "OceanPact (15,6%)" (composição da carteira).
_NUMERO_DE_TABELA = re.compile(r"\s*\(?[-+−]?\s?\d+(?:[,.]\d+)?\s*(?:%|p\.?p\.?|bps)")


def nome_no_texto(nome: str, trecho: str) -> bool:
    """O nome aparece como nome próprio (com maiúscula e palavra inteira), não como palavra comum ("viver")."""
    nome = (nome or "").strip()
    if len(nome) < 3 or nome.lower() in _NOMES_FORA or not nome[0].isupper() and not nome[0].isdigit():
        return False
    return bool(ocorrencias(nome, trecho))


# Material de crédito/renda fixa fala de emissores de dívida, não de tese em ações.
_DOC_FORA = re.compile(r"cr[eé]dito privado|renda fixa|deb[eê]ntures?|material de apoio|high yield", re.IGNORECASE)
_HIFEN = re.compile(r"(\w)- (?=[a-zà-ú])")


def limpar(trecho: str) -> str:
    """Espaços normalizados e hifenização de PDF desfeita ("veloci- dade" → "velocidade")."""
    return _HIFEN.sub(r"\1", " ".join((trecho or "").split()))


# Cabeçalhos que o PDF cola no início do parágrafo ("Índice 2", "Indice 3 Nesse contexto ...") e o
# cabeçalho de página das cartas ("CARTA AOS INVESTIDORES: JULHO DE 2026 | HIX CAPITAL 20 OceanPact ...").
_CABECALHO = re.compile(r"^(?:[ÍI]ndice|Sum[áa]rio)\s*\d*\s*", re.IGNORECASE)
_CABECALHO_PAGINA = re.compile(r"^\s*CARTAS? (?:AOS?|DO|DE) [^|]{0,80}\|[^0-9|]{0,40}?\b\d{1,3}\s+")
# Fim de frase seguido de início de frase (maiúscula, número ou aspas).
_FRASE = re.compile(r"(?<=[.!?;])\s+(?=[\"“(]?[A-ZÀ-Ú0-9])")
# Frase de mercado em geral: a empresa entra como parte do índice ("Ibovespa ex-Petro e Vale").
_MACRO = re.compile(r"Ibovespa|\bIBOV\b|\bíndice\b|\bex-[A-Z]|S&P", re.IGNORECASE)


def abre_a_secao(nome: str, titulo: str) -> bool:
    """O nome abre o título da seção ("OceanPact A fusão..."), ou o abre depois de um rótulo em
    maiúsculas ("INCORPORADORAS MINHA CASA MINHA VIDA | TENDA E PLANO&PLANO"). Empresa citada na prosa
    que segue o título não é dona da seção."""
    inicios = [titulo]
    partes = titulo.split("|")
    for i in range(1, len(partes)):
        rotulo = "|".join(partes[:i])
        if rotulo.strip() and rotulo == rotulo.upper():
            inicios.append(partes[i] if i == len(partes) - 1 else "|".join(partes[i:]))
    padrao = re.compile(re.escape(nome) + r"(?!\w)", re.IGNORECASE)
    return any(padrao.match(s.lstrip()) for s in inicios)


def titulo_da_pagina(trecho: str) -> str | None:
    """Título da seção logo depois do cabeçalho de página, quando a janela começa nele."""
    m = _CABECALHO_PAGINA.match(trecho or "")
    return trecho[m.end():m.end() + 70] if m else None


def _sem_cabecalho(trecho: str) -> str:
    t = _CABECALHO_PAGINA.sub("", trecho or "")
    return _CABECALHO.sub("", t).strip()


def recortar(nome: str, trecho: str) -> str:
    """O trecho começa na frase da primeira citação que conta (fora tabela e crédito de gráfico).

    A janela da triagem é uma fatia de texto que às vezes começa no parágrafo anterior (fim do texto sobre
    outra empresa), numa tabela ou num cabeçalho de página; o que vem antes não é sobre ela. Sem citação
    que conte, devolve vazio."""
    t = _sem_cabecalho(trecho)
    achados = ocorrencias(nome, t)
    if not achados:
        return ""
    inicio = 0
    for f in _FRASE.finditer(t):
        if f.end() > achados[0].start():
            break
        inicio = f.end()
    return t[inicio:]


def contagem(nome: str, trecho: str) -> int:
    return len(ocorrencias(nome, trecho))


def assunto_principal(nome: str, trecho: str) -> bool:
    """A empresa é o assunto do parágrafo, não uma citação de passagem (cliente, concorrente, índice):
    o nome abre o parágrafo, fora de frase sobre o mercado em geral, ou volta a aparecer nele."""
    achados = ocorrencias(nome, trecho)
    if not achados:
        return False
    if len(achados) >= 2:
        return True
    # Só a parte da frase logo antes do nome: "Ibovespa ex-Petro e Vale" é a Vale como parte do índice;
    # "A Compass negocia com desconto em relação ao índice" continua sendo sobre a Compass.
    antes = trecho[:achados[0].start()].rsplit(". ", 1)[-1][-40:]
    return achados[0].start() < min(150, 0.3 * len(trecho)) and not _MACRO.search(antes)


def sobrepostas(a: str, b: str, n: int = 120) -> bool:
    """Duas janelas cobrem a mesma passagem quando um pedaço do começo ou do fim de uma está na outra."""
    curta, longa = sorted((a, b), key=len)
    pedacos = [curta[:n], curta[-n:]] if len(curta) > n else [curta]
    return any(p in longa for p in pedacos)


def dia_do_documento(d: dict, hoje: date) -> str | None:
    """Referência não pode ser depois da publicação nem no futuro (datas de período estimadas pelo fim
    do ano viravam "31 dez" numa carta de julho). Fica a menor data válida até hoje."""
    datas = []
    for k in ("data_versao", "data_referencia", "data_publicacao"):
        try:
            v = date.fromisoformat(str(d.get(k) or "")[:10])
        except ValueError:
            continue
        if v <= hoje:
            datas.append(v)
    return min(datas).isoformat() if datas else None


def _ro(p: Path) -> sqlite3.Connection | None:
    if not p.is_file():
        return None
    c = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def _tabelas(c: sqlite3.Connection) -> set[str]:
    return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def substantivo(trecho: str) -> bool:
    """Parágrafo com argumento: comprido, com frases, poucos números soltos e sem aviso legal."""
    t = " ".join((trecho or "").split())
    if len(t) < MIN_CARACTERES or _RUIDO.search(t):
        return False
    letras = sum(ch.isalpha() for ch in t)
    digitos = sum(ch.isdigit() for ch in t)
    if letras < 0.6 * len(t) or digitos > 0.12 * len(t):
        return False
    palavras = t.split()
    curtas = sum(1 for p in palavras if len(p) <= 2)
    # Tabelas extraídas de PDF viram sequências de palavras soltas sem pontuação.
    return t.count(".") + t.count(";") + t.count(",") >= 3 and curtas < 0.45 * len(palavras)


def nomes_gestoras() -> dict[str, str]:
    """slug → nome curto que o Radar usa (o mesmo de `nomes_radar`, quando houver)."""
    try:
        reg = json.loads(files("investir.gestoras.fontes").joinpath("registro.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for g in reg.get("gestoras", []):
        nome = (g.get("nomes_radar") or [None])[0] or re.split(r"\s*[(\-–]", g.get("nome") or g["slug"])[0]
        out[g["slug"]] = nome.strip() or g["slug"]
    return out


def _tickers_por_empresa(home: Path, ids: set[str]) -> dict[str, tuple[str, list[str]]]:
    """id da entidade → (nome, tickers), usando o mesmo dicionário da triagem."""
    from ..gestoras.teses import entidades

    dic = entidades.dicionario(home=home)
    out = {}
    for eid in ids:
        ent = dic.entidades.get(eid)
        if ent is not None and ent.tickers:
            out[eid] = (ent.nome, [t.upper() for t in ent.tickers])
    return out


def _ticker_principal(tickers: list[str], liquidez: dict[str, float]) -> str:
    """Um papel por empresa (PETR4, não PETR3 e PETR4), para cair num só cartão."""
    return max(tickers, key=lambda t: (liquidez.get(t, -1.0), t.endswith(("4", "11")), -len(t)))


def _liquidez(home: Path) -> dict[str, float]:
    m = _ro(home / "mercado.sqlite")
    if m is None:
        return {}
    with closing(m):
        try:
            return {r[0]: float(r[1] or 0) for r in m.execute(
                "SELECT ticker, json_extract(payload, '$.liquidez_2m') FROM fundamentos f WHERE data=(SELECT MAX(data) FROM fundamentos g WHERE g.ticker=f.ticker)")}
        except sqlite3.Error:
            return {}


class BasesAusentes(RuntimeError):
    """As bases das cartas não existem ou ainda não têm as tabelas da extração."""


def montar(home: Path | None = None, hoje: date | None = None) -> list[Item]:
    """Itens de trecho. Levanta BasesAusentes quando não há como ler as menções (lacuna, não 'nada novo')."""
    home = home or config.home()
    hoje = hoje or date.today()
    ct = _ro(home / "terminal" / "terminal.sqlite")
    cf = _ro(home / "gestoras" / "fontes.sqlite")
    if ct is None or cf is None:
        for c in (ct, cf):
            if c is not None:
                c.close()
        raise BasesAusentes("Bases das cartas de gestoras ausentes.")
    with closing(ct), closing(cf):
        if "gt_mencoes" not in _tabelas(ct) or "documentos" not in _tabelas(cf):
            raise BasesAusentes("Extração das cartas ainda não inicializada.")
        # A data lida no PDF fica na versão; a do documento pode ser estimada pelo nome do arquivo
        # (fim do ano, no futuro). Mesma precedência de ingestao.pendentes_de_leitura.
        versao = ("(SELECT v.data_referencia FROM versoes v WHERE v.documento=d.id AND v.data_referencia IS NOT NULL"
                  " ORDER BY v.n DESC LIMIT 1)" if "versoes" in _tabelas(cf) else "NULL")
        docs = {r["id"]: dict(r) for r in cf.execute(
            "SELECT d.id, d.gestora, d.url, d.titulo, d.tipo, d.classe, d.data_referencia, d.data_publicacao,"
            f" d.duplicata_de, {versao} AS data_versao FROM documentos d")}
        mencoes = ct.execute(
            "SELECT documento, empresa, nome_citado, pagina, trecho FROM gt_mencoes "
            "WHERE resolucao='resolvida' AND empresa IS NOT NULL ORDER BY documento, pagina").fetchall()
    corte = (hoje - timedelta(days=JANELA_DIAS)).isoformat()
    # Menções por documento, página e empresa (só nomes próprios específicos), para saber de quem é a seção.
    por_pagina: dict[tuple[str, int], dict[str, int]] = {}
    # Página que abre com título de seção ("... | HIX CAPITAL 20 OceanPact A fusão com a CBO") é dessa empresa.
    donos_pagina: dict[tuple[str, int], set[str]] = {}
    for m in mencoes:
        titulo = titulo_da_pagina(limpar(m["trecho"]))
        nome = (m["nome_citado"] or "").strip()
        if (m["pagina"] is not None and titulo and len(nome) >= 3 and nome.lower() not in _NOMES_FORA
                and abre_a_secao(nome, titulo)):
            donos_pagina.setdefault((m["documento"], m["pagina"]), set()).add(m["empresa"])
    for m in mencoes:
        if m["pagina"] is None or not nome_no_texto(m["nome_citado"], m["trecho"] or ""):
            continue
        n = por_pagina.setdefault((m["documento"], m["pagina"]), {})
        n[m["empresa"]] = n.get(m["empresa"], 0) + 1

    def dono_da_secao(doc: str, pagina: int | None, empresa: str) -> bool:
        if pagina is None:
            return True
        donos = donos_pagina.get((doc, pagina))
        if donos:
            return empresa in donos
        soma: dict[str, int] = {}
        for p in (pagina - 1, pagina, pagina + 1):
            for e, k in por_pagina.get((doc, p), {}).items():
                soma[e] = soma.get(e, 0) + k
        minha = soma.get(empresa, 0)
        return all(k < DOMINANCIA * max(minha, 1) for e, k in soma.items() if e != empresa)

    grupos: dict[tuple[str, str], list[dict[str, Any]]] = {}
    candidatos: list[tuple[str, str, str, int | None, str]] = []
    for m in mencoes:
        d = docs.get(m["documento"])
        if d is None or d["duplicata_de"] or d["classe"] == "noticia" or _DOC_FORA.search(d["titulo"] or ""):
            continue
        dia = dia_do_documento(d, hoje)
        if not dia or dia < corte:
            continue
        original = limpar(m["trecho"])
        texto_m = recortar(m["nome_citado"], original)
        if (not substantivo(texto_m) or not nome_no_texto(m["nome_citado"], texto_m)
                or not assunto_principal(m["nome_citado"], texto_m)
                or not dono_da_secao(m["documento"], m["pagina"], m["empresa"])):
            continue
        candidatos.append((m["documento"], m["empresa"], original, texto_m, m["pagina"], m["nome_citado"]))
    # Um mesmo parágrafo (tabela de contribuição, página com várias empresas) fica só com a empresa
    # que ele mais cita; empate é parágrafo de várias empresas e não vai para nenhuma.
    por_paragrafo: dict[tuple[str, str], dict[str, int]] = {}
    for doc, emp, original, _, _, nome in candidatos:
        n = por_paragrafo.setdefault((doc, original), {})
        n[emp] = max(n.get(emp, 0), contagem(nome, original))
    for doc, emp, original, texto, pagina, nome in candidatos:
        n = por_paragrafo[(doc, original)]
        melhor = max(n.values())
        if n[emp] < melhor or sum(1 for v in n.values() if v == melhor) > 1:
            continue
        g = grupos.setdefault((doc, emp), [])
        # Janelas vizinhas se sobrepõem: fica a mais longa de cada passagem.
        repetida = next((x for x in g if sobrepostas(texto, x["texto"])), None)
        if repetida is None:
            g.append({"texto": texto, "pagina": pagina, "nome_citado": nome,
                      "secao": emp in donos_pagina.get((doc, pagina), set())})
        elif len(texto) > len(repetida["texto"]):
            repetida.update(texto=texto, pagina=pagina,
                            secao=emp in donos_pagina.get((doc, pagina), set()))
    if not grupos:
        return []
    empresas = _tickers_por_empresa(home, {e for _, e in grupos})
    liquidez = _liquidez(home)
    nomes = nomes_gestoras()
    itens = []
    for (doc_id, eid), paragrafos in grupos.items():
        if eid not in empresas:
            continue
        nome, tks = empresas[eid]
        tks = [t for t in tks if not _TICKERS_FORA.match(t)]
        if not tks:
            continue
        d = docs[doc_id]
        # Primeiro os da seção da própria empresa, depois os mais longos; no cartão, na ordem do documento.
        escolhidos = sorted(sorted(paragrafos, key=lambda p: (not p["secao"], -len(p["texto"])))[:MAX_POR_CARTA],
                            key=lambda p: (p["pagina"] or 0))
        gestora = nomes.get(d["gestora"], d["gestora"])
        tk = _ticker_principal(tks, liquidez)
        dia = dia_do_documento(d, hoje)
        paginas = sorted({p["pagina"] for p in escolhidos if p["pagina"] is not None})
        itens.append(Item(
            chave=f"trecho:{doc_id}:{eid}",
            tipo="carta",
            fonte=gestora,
            titulo=f"{gestora} escreveu sobre {escolhidos[0]['nome_citado'] or nome} · {d['titulo']}"[:300],
            resumo="\n\n".join(p["texto"] for p in escolhidos)[:2000],
            url=d["url"],
            tickers=[tk],
            data_evento=dia,
            forca=0.6,
            payload={"origem": ORIGEM, "documento": doc_id, "empresa": eid, "nome": nome, "paginas": paginas,
                     "gestora_slug": d["gestora"], "titulo_documento": d["titulo"]},
        ))
    return itens


def coletar(c: sqlite3.Connection, home: Path | None = None, hoje: date | None = None) -> dict[str, Any]:
    """Grava os trechos novos no radar.sqlite. Sem as bases das gestoras, é erro (lacuna), não sucesso."""
    try:
        itens = montar(home, hoje)
    except BasesAusentes as e:
        return {"status": ERRO, "detalhe": str(e)}
    novos = gravar(c, itens, commit=False)
    # Os já gravados e intocados recebem a versão atual (data, páginas, papel, texto); triados,
    # vinculados a tese ou com ação registrada ficam como estão.
    intocado = ("estado='novo' AND tese_id IS NULL AND triado_em IS NULL"
                " AND NOT EXISTS (SELECT 1 FROM acoes a WHERE a.item_id=itens.id)")
    for it in itens:
        c.execute(
            f"UPDATE itens SET titulo=?, resumo=?, url=?, tickers=?, data_evento=?, payload=? WHERE chave=? AND {intocado}",
            (it.titulo[:300], it.resumo[:2000], it.url, json.dumps(sorted(set(it.tickers))), str(it.data_evento)[:10],
             json.dumps(it.payload, ensure_ascii=False, default=str), it.chave))
    # Itens de trecho são derivados: os que a regra atual não produz mais saem, desde que ninguém
    # tenha mexido neles (sem triagem, sem vínculo com tese, sem ação registrada). Os que só saíram
    # da janela de datas ficam: envelhecer não é motivo para apagar.
    atuais = {it.chave for it in itens}
    corte = ((hoje or date.today()) - timedelta(days=JANELA_DIAS)).isoformat()
    velhos = [r[0] for r in c.execute(
        "SELECT chave FROM itens i WHERE chave LIKE 'trecho:%' AND estado='novo' AND tese_id IS NULL"
        " AND triado_em IS NULL AND data_evento >= ? AND NOT EXISTS (SELECT 1 FROM acoes a WHERE a.item_id=i.id)",
        (corte,)) if r[0] not in atuais]
    c.executemany("DELETE FROM itens WHERE chave=? AND estado='novo' AND tese_id IS NULL", [(k,) for k in velhos])
    c.commit()
    return {"status": COM_NOVIDADES if novos else SEM_NOVIDADES, "novos": novos, "trechos": len(itens),
            "retirados": len(velhos)}
