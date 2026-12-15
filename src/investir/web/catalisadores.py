"""Tela `/catalisadores` e `/catalisadores/{id}` no painel web (somente leitura) (ADR 004 §6.4).

Lê `terminal/terminal.sqlite` por `terminal.banco.abrir_leitura` e tolera ausência do banco ou das tabelas `gc_*`.
Nunca fabrica data: exibe cada intervalo com a precisão de origem ("2º sem. 2027", "01 abr a 15 mai 2026")
e a marca derivada "vencido, sem confirmação" quando o prazo passa sem evidência de ocorrência.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import date, timedelta
from urllib.parse import quote, urlsplit

from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, Response

from .. import config, estudo
from ..gestoras.catalisadores import banco as gcal
from ..gestoras.catalisadores.modelo import formatar_intervalo, hoje_painel
from ..gestoras.teses import banco as gtbanco
from ..pesquisa import banco as pbanco
from ..terminal import banco as tbanco
from ..terminal import evidencia as tev
from ..terminal.investigacoes import _trecho_nega_data_evento
from ..teses.modelo import Medida
from . import dados, paginas
from .paginas import e, quando

CAT_ID = re.compile(r"^k[a-f0-9]{15}$")

AVISO = (
    '<p class="tr-aviso" role="note"><strong>Material de estudo.</strong> Não é recomendação de compra ou venda. '
    "Datas confirmadas vêm de documentos oficiais; datas inferidas declaram a regra e a fonte; nenhuma data é inventada.</p>"
)

ESTADOS_ROTULO: dict[str, tuple[str, str]] = {
    "confirmado": ("Confirmado", "feita"),
    "inferido": ("Inferido", "pendente"),
    "ocorrido": ("Ocorrido", "feita"),
    "invalidado": ("Invalidado", "neutra"),
}

ORIGEM_ROTULO: dict[str, str] = {
    "ipe": "CVM IPE",
    "sec": "SEC EDGAR",
    "ri": "RI (oficial)",
    "gestora": "Carta de gestora",
    "falsificador": "Falsificador",
    "setorial": "Calendário oficial (setorial ou macro)",
}

TIPO_ROTULO: dict[str, str] = {
    "resultado": "Resultado",
    "assembleia": "Assembleia",
    "provento": "Provento",
    "evento_corporativo": "Evento corporativo",
    "regulatorio": "Regulatório",
    "guidance": "Guidance",
    "dado_setorial": "Dado setorial",
    "macro": "Macro",
    "vencimento": "Vencimento",
    "checagem": "Checagem",
    "outro": "Outro",
}

PAPEL_ROTULO: dict[str, str] = {
    "gatilho": "gatilho",
    "confirma": "confirma",
    "falsifica": "falsifica",
}

JANELAS: tuple[tuple[str, str], ...] = (
    ("padrao", "Janela padrão (−60d a +365d)"),
    ("30", "Próximos 30 dias"),
    ("90", "Próximos 90 dias"),
    ("180", "Próximos 180 dias"),
    ("365", "Próximos 12 meses"),
    ("passados", "Últimos 180 dias"),
    ("todos", "Todas as datas"),
)

TICKER = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,11}$")
SLUG = re.compile(r"^[a-z0-9-]{1,80}$")

SITUACAO_TEXTO = {
    "banco_ausente": "O banco do terminal ainda não existe neste servidor; nenhum catalisador foi coletado.",
    "tabelas_ausentes": "As tabelas de catalisadores ainda não foram preparadas neste servidor.",
    "sem_dados": "A leitura do calendário funcionou e não há eventos registrados.",
    "sem_prova": "A leitura achou lacuna de prova: falta documento ou data oficial para fechar um evento.",
    "sem_eventos_futuros": "Não há próximos eventos nesta leitura. Prazo vencido sem documento novo fica marcado como vencido, sem confirmação.",
    "ok": "Leitura do calendário disponível para acompanhamento.",
    "parcial": "Leitura parcial: há eventos e também lacunas de fonte.",
    "ilegivel": "O calendário está ilegível. Nenhum evento foi inventado.",
}

REV_ROTULO = {
    "remarcacao": "Remarcação",
    "revisao_anterior": "Versão anterior recebida depois",
    "cancelamento": "Cancelamento",
    "comprovacao_adicional": "Comprovação adicional",
    "remarcacao_oficina": "Remarcação da Oficina",
    "retirado_oficina": "Prazo retirado",
    "reativado_oficina": "Prazo reativado",
}

FONTE_EV: dict[str, str] = {
    "sec": "SEC (EDGAR)",
    "cvm": "CVM",
    "ri": "Relações com investidores",
    "gestora": "Gestora",
    "imprensa": "Imprensa",
    "bcb": "Banco Central",
    "ibge": "IBGE",
    "anp": "ANP",
    "aneel": "ANEEL",
    "b3": "B3",
    "manual": "Manual",
}


@contextmanager
def _terminal():
    c = tbanco.abrir_leitura()
    try:
        yield c
    finally:
        if c is not None:
            c.close()


def _pagina(request: Request, titulo: str, corpo: str, status: int = 200) -> HTMLResponse:
    email = getattr(request.state, "email", "dev@local")
    html = paginas._layout(
        titulo,
        "catalisadores",
        email,
        '<link rel="stylesheet" href="/static/terminal.css">\n' + corpo,
        paginas.selo(dados.integridade()),
    )
    return HTMLResponse(html, status_code=status)


def _pil(texto: str, tom: str, dica: str = "") -> str:
    t = f' title="{e(dica)}"' if dica else ""
    return f'<span class="pilula {tom}"{t}>{e(texto)}</span>'


def _dia(d: str | date | None) -> str:
    if not d:
        return "—"
    dt = date.fromisoformat(str(d)[:10]) if not isinstance(d, date) else d
    return paginas.data_curta(dt)


def _blocos(mudou: str, importa: str, investigar: str, lacunas: str) -> str:
    itens = (
        ("O que mudou", mudou),
        ("Por que importa", importa),
        ("O que investigar", investigar),
        ("Lacunas", lacunas),
    )
    return '<section class="tr-quatro">' + "".join(
        f'<div class="tr-q"><h2>{t}</h2>{c}</div>' for t, c in itens
    ) + "</section>"


def _lista(itens: list[str], vazio: str) -> str:
    if not itens:
        return f'<p class="mudo">{e(vazio)}</p>'
    return "<ul>" + "".join(f"<li>{i}</li>" for i in itens) + "</ul>"


MACRO_ROTULO: dict[str, str] = {
    "macro:copom": "Copom (Banco Central)",
    "macro:ipca": "IPCA (IBGE)",
    "macro:pib": "PIB (IBGE)",
}


def _rotulo_sujeito(suj: str) -> str:
    """Nome legível do sujeito: macro conhecido, ticker de empresa externa ou código do emissor."""
    if suj in MACRO_ROTULO:
        return MACRO_ROTULO[suj]
    if suj.startswith("empresa:ext:"):
        return suj.removeprefix("empresa:ext:").upper()
    if suj.startswith("empresa:cvm:"):
        return f"CVM {suj.removeprefix('empresa:cvm:')}"
    if suj.startswith("empresa:sec:"):
        return f"SEC CIK {suj.removeprefix('empresa:sec:')}"
    if suj.startswith("macro:"):
        return suj.removeprefix("macro:").replace("-", " ").capitalize()
    return suj


def _nome(item: dict) -> str:
    return item.get("ticker") or _rotulo_sujeito(item.get("sujeito") or "")


_SEPARADOR = re.compile(r"\s*\|\|+\s*")


def _desc(item: dict) -> str:
    """Descrição sem o separador `||` que o IPE da CVM usa entre campos."""
    return _SEPARADOR.sub(" · ", item.get("descricao") or "").strip(" ·")


def _impacto(item: dict) -> str:
    """Impacto; para checagens de falsificador, refeito da medida para mostrar o limiar legível."""
    m = item.get("medida")
    if item.get("origem") == "falsificador" and m:
        try:
            return f"Se {Medida.model_validate(m).texto()}, invalida ou exige revisão da tese."
        except ValueError:
            pass
    return item.get("impacto") or ""


def _norm_sujeito(suj: str | None) -> str:
    """`empresa:cvm:005410` e `empresa:cvm:5410` são o mesmo emissor; idem para CIK da SEC."""
    s = (suj or "").strip()
    m = re.fullmatch(r"(empresa:)?(cvm|sec):0*(\d+)", s, re.IGNORECASE)
    if m:
        return f"empresa:{m.group(2).lower()}:{m.group(3) or '0'}"
    return s


def _emissor_canonico(valor: str | None) -> str | None:
    """Forma canônica `cvm:<int>` ou `sec:<cik10>` para URLs e desambiguação de emissor."""
    s = (valor or "").strip()
    m = re.fullmatch(r"(?:empresa:)?(cvm|sec):([0-9]+)", s, re.IGNORECASE)
    if not m:
        return None
    fonte = m.group(1).lower()
    dig = m.group(2)
    if fonte == "cvm":
        return f"cvm:{int(dig)}"
    n = int(dig)
    if n <= 0 or len(str(n)) > 10:
        return None
    return f"sec:{str(n).zfill(10)}"


def _sujeito_html(item: dict, indice: dict | None = None) -> str:
    """Empresa pelo identificador resolvido. Sem resolução, o código aparece sem link.

    O ticker do evento só vira link se estiver no cadastro e pertencer ao mesmo
    emissor do sujeito. Ticker de outra empresa ou fora do cadastro fica em texto.
    Quando o ticker pertence a mais de um emissor no cadastro, o link inclui
    `?emissor=<canonico>` para abrir diretamente a ficha do emissor certo.
    """
    indice = indice or {}
    suj = item.get("sujeito") or ""
    suj_n = _norm_sujeito(suj)
    tk = (item.get("ticker") or "").strip().upper()
    bruto_tk = indice.get("por_ticker", {}).get(tk) if tk else None
    # Um ticker pode identificar mais de um emissor nos cadastros: cada um é um registro
    # próprio e só o registro do sujeito do evento pode virar link.
    infos_tk = [bruto_tk] if isinstance(bruto_tk, dict) else list(bruto_tk or [])
    info_suj = indice.get("por_sujeito", {}).get(suj_n) if suj else None
    empresa = suj_n.startswith("empresa:")
    if empresa:
        info_tk = next(
            (i for i in infos_tk if suj_n in i.get("sujeitos", set()) or _norm_sujeito(i.get("sujeito")) == suj_n),
            None,
        )
    else:
        info_tk = infos_tk[0] if len(infos_tk) == 1 else None

    def _link(tk_ok: str, info: dict) -> str:
        ident = info.get("emissor") or suj or tk_ok
        nome = info.get("nome")
        nota = ident if not nome else f"{nome} · {ident}"
        bruto_ok = indice.get("por_ticker", {}).get(tk_ok)
        infos_ok = [bruto_ok] if isinstance(bruto_ok, dict) else list(bruto_ok or [])
        href = f"/empresas/{quote(tk_ok)}"
        if len(infos_ok) > 1:
            em_canon = (
                _emissor_canonico(info.get("emissor"))
                or _emissor_canonico(info.get("sujeito"))
                or _emissor_canonico(suj)
            )
            if em_canon:
                href = f'/empresas/{quote(tk_ok)}?emissor={quote(em_canon, safe=":")}'
        return (
            f'<a href="{href}"><b>{e(tk_ok)}</b></a>'
            f'<div class="tr-nota">{e(nota)}</div>'
        )

    if tk and TICKER.match(tk) and infos_tk:
        if info_tk is not None:
            return _link(tk, info_tk)
        if not empresa:
            return (
                f'<span><b>{e(tk)}</b></span>'
                f'<div class="tr-nota">{e(_rotulo_sujeito(suj))} · ticker identifica mais de uma empresa '
                f'no cadastro; identificador ambíguo, sem link</div>'
            )
        return (
            f'<span><b>{e(tk)}</b></span>'
            f'<div class="tr-nota">{e(_rotulo_sujeito(suj))} · ticker de outro emissor no cadastro; '
            f'identificador incompatível, sem link</div>'
        )
    if tk:
        nota = "ticker fora do cadastro" if info_suj is not None else "identificador não resolvido"
        return (
            f'<span><b>{e(tk)}</b></span>'
            f'<div class="tr-nota">{e(_rotulo_sujeito(suj))} · {nota}</div>'
        )
    if info_suj is not None and TICKER.match(info_suj.get("ticker") or ""):
        return _link(info_suj["ticker"], info_suj)
    return f'<span title="{e(suj)}">{e(_rotulo_sujeito(suj))}</span>'


def _vinculo_do_emissor(info: dict | None, item: dict | None) -> bool:
    """A tese é do emissor do evento? Existir não basta: emissor explícito incompatível derruba.

    Sem `item` ou sem ficha da tese (`info`), não há como confrontar e vale a existência.
    Tese com emissor explícito (`cvm:`/`sec:`/sujeito `empresa:`) só sustenta evento do
    mesmo sujeito; sem emissor, sustenta pelo ticker do evento.
    """
    if info is None or item is None:
        return True
    emissor = info.get("emissor")
    if emissor:
        return emissor == _norm_sujeito(item.get("sujeito"))
    tk_tese = (info.get("ticker") or "").strip().upper()
    tk_evento = (item.get("ticker") or "").strip().upper()
    return bool(tk_tese) and tk_tese == tk_evento


def _alvo_html(v: dict, teses_nomes: dict[str, str], sustentados: dict | None = None,
               item: dict | None = None) -> str:
    """Tema ou tese só viram link quando o alvo existe e é do emissor do evento."""
    sustentados = sustentados or {"oficina": set(), "temas": set(), "gt": set()}
    alvo = v["alvo"]
    papel = PAPEL_ROTULO.get(v["papel"], v["papel"])
    papel_html = f' <span class="mudo">({e(papel)})</span>'
    if alvo.startswith("oficina:"):
        oid = alvo[8:]
        if (oid.isdigit() and oid in sustentados["oficina"]
                and _vinculo_do_emissor((sustentados.get("oficina_info") or {}).get(oid), item)):
            return f'<a class="tr-ev" href="/teses/{e(oid)}">oficina #{e(oid)}</a>{papel_html}'
        return f'<span class="tr-ev" title="{e(alvo)}">oficina #{e(oid)} · vínculo não sustentado</span>{papel_html}'
    if alvo.startswith("tema:"):
        slug = alvo[5:]
        if slug in sustentados["temas"] and SLUG.fullmatch(slug):
            return f'<a class="tr-ev" href="/explorador/tema/{e(slug)}">{e(alvo)}</a>{papel_html}'
        return f'<span class="tr-ev" title="{e(alvo)}">{e(alvo)} · vínculo não sustentado</span>{papel_html}'
    rot = teses_nomes.get(alvo, alvo)
    if alvo.startswith("gt:"):
        gid = alvo[3:]
        if gid in sustentados["gt"] and _vinculo_do_emissor((sustentados.get("gt_info") or {}).get(gid), item):
            return f'<a class="tr-ev" href="/gestoras/teses/{quote(gid)}">{e(rot)}</a>{papel_html}'
        return f'<span class="tr-ev" title="{e(alvo)}">{e(rot)} · vínculo não sustentado</span>{papel_html}'
    return f'<span class="tr-ev" title="{e(alvo)}">{e(rot)}</span>{papel_html}'


def _anexar_documento(c: sqlite3.Connection, item: dict) -> None:
    ev_id = item.get("evidencia_vigente") or item.get("evidencia")
    doc = None
    trecho = ""
    if ev_id:
        try:
            ev = tev.obter(c, ev_id)
        except sqlite3.Error:
            ev = None
        if ev is not None:
            publicado = getattr(ev, "publicado_em", None)
            trecho = getattr(ev, "trecho", "") or ""
            doc = {
                "id": ev.id,
                "fonte": ev.fonte,
                "url": ev.url,
                "sha": ev.conteudo_sha256,
                "localizador": ev.localizador,
                "publicado_em": publicado.isoformat() if hasattr(publicado, "isoformat") else (publicado or None),
            }
    item["documento"] = doc
    if (
        item.get("estado") == "confirmado"
        and not item.get("confirmacao_sem_prova")
        and _trecho_nega_data_evento(trecho)
    ):
        item["confirmacao_sem_prova"] = True
        item["status_exibicao"] = "Sem prova da data"
        item["vencido_sem_confirmacao"] = False


def _selo_estado(item: dict) -> tuple[str, str]:
    """Rótulo e tom do estado como o calendário o projeta (nunca "Confirmado" sem o dia comprovado)."""
    if item.get("confirmacao_sem_prova") or item.get("status_exibicao") == "Sem prova da data":
        return "Sem prova da data", "alerta"
    if item.get("substituido") or item.get("retirado"):
        return item.get("status_exibicao") or ("Substituído" if item.get("substituido") else "Retirado"), "neutra"
    return ESTADOS_ROTULO.get(item["estado"], (item["estado"], "neutra"))


def _selo_historico_estado(det: dict, h: dict, evs_detalhe: dict) -> tuple[str, str]:
    """Rótulo e tom de cada linha do histórico de estados (nunca exibe "Confirmado" sem prova)."""
    if h.get("confirmacao_sem_prova") or h.get("status_exibicao") == "Sem prova da data":
        return "Sem prova da data", "alerta"
    estado = h.get("estado") or ""
    if estado == "confirmado":
        ev_id = h.get("evidencia") or det.get("evidencia")
        ev_obj = evs_detalhe.get(ev_id) if ev_id else None
        trecho = (ev_obj.get("trecho") if isinstance(ev_obj, dict) else "") or ""
        if _trecho_nega_data_evento(trecho):
            return "Sem prova da data", "alerta"
        if "confirmacao_sem_prova" not in h:
            if det.get("confirmacao_sem_prova") and (
                not h.get("evidencia") or h.get("evidencia") == det.get("evidencia_vigente")
            ):
                return "Sem prova da data", "alerta"
            if not ev_id:
                return "Sem prova da data", "alerta"
    rot, tom = ESTADOS_ROTULO.get(estado, (estado, "neutra"))
    if h.get("status_exibicao"):
        rot = str(h["status_exibicao"])
    return rot, tom


def _ident_cabecalho(det: dict, indice: dict | None = None) -> str:
    """Identificador curto do emissor/sujeito para exibição na primeira dobra do detalhe."""
    tk = (det.get("ticker") or "").strip().upper()
    suj = det.get("sujeito") or ""
    em = _emissor_canonico(suj)
    if tk and em:
        return f"{tk} · {em}"
    if em:
        return em
    if tk:
        return tk
    return _rotulo_sujeito(suj)


def _prova_html(item: dict) -> str:
    partes: list[str] = []
    doc = item.get("documento")
    if doc:
        partes.append(
            f'<a class="tr-ev" href="/evidencia/{e(doc["id"])}" title="Ver evidência literal">{e(doc["id"][:8])}</a>'
        )
        if doc.get("sha"):
            partes.append(f'<div class="tr-nota">SHA-256 {e(str(doc["sha"])[:16])}</div>')
        if doc.get("localizador"):
            partes.append(f'<div class="tr-nota">{e(doc["localizador"])}</div>')
    elif item.get("evidencia_vigente"):
        ev_id = item["evidencia_vigente"]
        partes.append(f'<a class="tr-ev" href="/evidencia/{e(ev_id)}">{e(str(ev_id)[:8])}</a>')
    versao = item.get("documento_versao_id")
    if versao:
        partes.append(f'<div class="tr-nota">documento {e(versao)}</div>')
    if item.get("regra"):
        partes.append(f'<div class="tr-nota">regra: <code>{e(item["regra"])}</code></div>')
    if not partes:
        return '<span class="mudo">sem documento nem regra</span>'
    return "".join(partes)


def _indice_empresas(c: sqlite3.Connection) -> dict:
    """Ticker e sujeito canônico resolvidos em `nos` ou em `pesquisa.sqlite`. Somente leitura.

    `por_ticker` guarda uma lista de registros, um por emissor: quando o mesmo ticker
    aparece para duas empresas nos cadastros, os registros não se fundem e nenhum
    sujeito é acrescentado à ficha do outro.
    """
    por_ticker: dict[str, list[dict]] = {}
    por_sujeito: dict[str, dict] = {}

    def _guardar(ticker: str | None, emissor: str | None, nome: str | None, sujeito: str | None) -> None:
        tk = (ticker or "").strip().upper()
        if not tk or not TICKER.match(tk):
            return
        em = emissor if isinstance(emissor, str) and emissor.startswith(("cvm:", "sec:")) else None
        chave = _norm_sujeito(sujeito) if sujeito else (_norm_sujeito(f"empresa:{em}") if em else f"tk:{tk}")
        info = por_sujeito.get(chave)
        if info is None:
            info = {"ticker": tk, "emissor": em, "nome": (nome or "").strip() or None,
                    "sujeito": chave, "sujeitos": {chave}}
            por_sujeito[chave] = info
        else:
            # Mesmo sujeito em outro cadastro só enriquece a própria ficha.
            if em and not info.get("emissor"):
                info["emissor"] = em
            if nome and not info.get("nome"):
                info["nome"] = nome.strip()
        if info not in por_ticker.setdefault(tk, []):
            por_ticker[tk].append(info)
        if em:
            alias = _norm_sujeito(f"empresa:{em}")
            info["sujeitos"].add(alias)
            por_sujeito.setdefault(alias, info)

    try:
        for r in c.execute("SELECT id, nome, emissor, tickers FROM nos WHERE tipo='empresa' AND anonimo=0"):
            try:
                tickers = json.loads(r["tickers"] or "[]")
            except (TypeError, ValueError):
                tickers = []
            for tk in tickers:
                if isinstance(tk, str):
                    _guardar(tk, r["emissor"], r["nome"], r["id"])
    except sqlite3.Error:
        pass

    cp = None
    try:
        cp = pbanco.abrir_leitura(config.home(criar=False) / "pesquisa" / "pesquisa.sqlite")
        if cp is not None:
            for r in cp.execute("SELECT id, nome, tickers FROM emissores"):
                try:
                    tickers = json.loads(r["tickers"] or "[]")
                except (TypeError, ValueError):
                    continue
                for tk in tickers:
                    if isinstance(tk, str):
                        _guardar(tk, r["id"], r["nome"], f"empresa:{r['id']}")
    except (sqlite3.Error, OSError, TypeError):
        pass
    finally:
        if cp is not None:
            cp.close()
    return {"por_ticker": por_ticker, "por_sujeito": por_sujeito}


def _emissor_explicito(valor: str | None) -> str | None:
    """Sujeito `empresa:<cvm|sec>:…` normalizado a partir de `cvm:`/`sec:`/sujeito; senão None."""
    s = (valor or "").strip()
    if s.startswith(("cvm:", "sec:")):
        return _norm_sujeito(f"empresa:{s}")
    norm = _norm_sujeito(s)
    return norm if norm.startswith("empresa:") else None


def _sustentados(c: sqlite3.Connection) -> dict:
    """Alvos que existem de fato: tese da Oficina, tema versionado ou tese de gestora.

    Além dos conjuntos de existência, devolve a ficha mínima de cada tese
    (`oficina_info`/`gt_info`: emissor explícito normalizado e ticker) para a
    renderização recusar vínculo de outro emissor gravado no calendário.
    """
    gt: set[str] = set()
    gt_info: dict[str, dict] = {}
    temas: set[str] = set()
    oficina_ids: set[str] = set()
    oficina_info: dict[str, dict] = {}
    try:
        if gtbanco.tabelas_existem(c):
            for r in c.execute("SELECT id, empresa, ticker FROM gt_teses"):
                gid = str(r["id"])
                gt.add(gid)
                gt_info[gid] = {"emissor": _emissor_explicito(r["empresa"]),
                                "ticker": (r["ticker"] or "").strip().upper() or None}
    except sqlite3.Error:
        pass
    try:
        for r in c.execute("SELECT DISTINCT tema FROM temas_versoes"):
            tema = str(r["tema"] or "")
            slug = tema[5:] if tema.startswith("tema:") else tema
            if slug:
                temas.add(slug)
    except sqlite3.Error:
        pass
    ofi = None
    try:
        from ..teses import oficina
        ofi = oficina.abrir_leitura()
        if ofi is not None:
            for item in oficina.listar(ofi):
                oid = str(item["id"])
                oficina_ids.add(oid)
                tese = item["tese"]
                oficina_info[oid] = {"emissor": _emissor_explicito(getattr(tese, "emissor", None)),
                                     "ticker": (getattr(tese, "ticker", "") or "").strip().upper() or None}
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    finally:
        if ofi is not None:
            ofi.close()
    return {"gt": gt, "temas": temas, "oficina": oficina_ids,
            "gt_info": gt_info, "oficina_info": oficina_info}


def _nota_sinal() -> str:
    try:
        sinal = estudo.adocao_catalisadores()
    except (sqlite3.Error, OSError, ValueError, TypeError, RecursionError):
        sinal = {
            "adotado": False,
            "motivo": "A leitura do acompanhamento falhou. O menu de Catalisadores permanece oculto.",
        }
    try:
        leitura = estudo.leitura_calendario()
    except (sqlite3.Error, OSError, ValueError, TypeError, RecursionError):
        leitura = {"ok": False, "motivo": "A leitura do calendário falhou."}
    partes = []
    if not sinal.get("adotado"):
        partes.append(sinal.get("motivo") or "")
    if not leitura.get("ok"):
        extra = leitura.get("motivo") or ""
        if sinal.get("adotado"):
            partes.append(
                "Há tese acompanhada, mas o calendário ainda não está legível. "
                "O menu volta quando essa leitura funcionar. " + extra
            )
        elif extra and extra not in (partes[0] if partes else ""):
            partes.append(extra)
    texto = " ".join(p.strip() for p in partes if p and p.strip())
    if not texto:
        return ""
    return f'<p class="aviso-parcial" role="note">{e(texto)}</p>'


def _data_fim_painel(item: dict) -> date:
    bruto = item.get("data_painel_fim") or item.get("data_fim")
    return date.fromisoformat(str(bruto)[:10])


def _nomes_teses_gt(c: sqlite3.Connection) -> dict[str, str]:
    if not gtbanco.tabelas_existem(c):
        return {}
    out: dict[str, str] = {}
    try:
        for r in c.execute("SELECT id, gestora, ticker, empresa FROM gt_teses"):
            alvo_emp = r["ticker"] or r["empresa"]
            out[f"gt:{r['id']}"] = f"{r['gestora']} · {alvo_emp}"
    except sqlite3.OperationalError:
        return {}
    return out


def _janela_datas(janela: str, de_q: str | None, ate_q: str | None, hoje: date) -> tuple[date, date]:
    if de_q or ate_q:
        de = date.fromisoformat(de_q) if de_q else (hoje - timedelta(days=60))
        ate = date.fromisoformat(ate_q) if ate_q else (hoje + timedelta(days=365))
        return de, ate
    if janela == "30":
        return hoje, hoje + timedelta(days=30)
    if janela == "90":
        return hoje, hoje + timedelta(days=90)
    if janela == "180":
        return hoje, hoje + timedelta(days=180)
    if janela == "365":
        return hoje, hoje + timedelta(days=365)
    if janela == "passados":
        return hoje - timedelta(days=180), hoje
    if janela == "todos":
        return date(2000, 1, 1), date(2045, 12, 31)
    return hoje - timedelta(days=60), hoje + timedelta(days=365)


def _vazio(request: Request, motivo: str) -> HTMLResponse:
    corpo = f"""<section class="cabeca"><div><h1>Calendário de catalisadores</h1>
<p class="sub">{e(motivo)}</p></div></section>
{_nota_sinal()}
<section class="bloco"><p class="vazio">Nenhum catalisador registrado ainda. Para popular a partir das fontes oficiais
e teses coletadas, rode <code>investir-gestoras catalisadores coletar</code>.</p>
<p class="mudo">A rota continua em leitura. O menu só mostra Catalisadores quando o calendário abre e há tese acompanhada.</p></section>
{AVISO}"""
    return _pagina(request, "Catalisadores", corpo)


async def tela(request: Request) -> Response:
    estado_q = (request.query_params.get("estado") or "").strip().lower()
    sujeito_q = (request.query_params.get("sujeito") or "").strip()[:80]
    janela_q = (request.query_params.get("janela") or "padrao").strip().lower()
    de_q = (request.query_params.get("de") or "").strip() or None
    ate_q = (request.query_params.get("ate") or "").strip() or None
    hoje_q = (request.query_params.get("hoje") or "").strip() or None

    if estado_q and estado_q not in ESTADOS_ROTULO:
        return PlainTextResponse("Estado inválido.", status_code=400)
    try:
        hoje = date.fromisoformat(hoje_q) if hoje_q else hoje_painel()
        de, ate = _janela_datas(janela_q, de_q, ate_q, hoje)
    except ValueError:
        return PlainTextResponse("Data inválida: use AAAA-MM-DD.", status_code=400)
    if de > ate:
        return PlainTextResponse("A data inicial precisa ser anterior ou igual à final.", status_code=400)

    with _terminal() as c:
        if c is None:
            caminho = config.home(criar=False) / "terminal" / "terminal.sqlite"
            if caminho.is_file():
                return _vazio(request, SITUACAO_TEXTO["ilegivel"])
            return _vazio(request, SITUACAO_TEXTO["banco_ausente"])
        try:
            if not gcal.tabelas_existem(c):
                return _vazio(request, SITUACAO_TEXTO["tabelas_ausentes"])
            todos = gcal.calendario(
                c,
                de=de,
                ate=ate,
                estados=[estado_q] if estado_q else None,
                hoje=hoje,
            )
            leitura = gcal.proximos_eventos(c, hoje=hoje, horizonte_dias=365)
            teses_nomes = _nomes_teses_gt(c)
            indice = _indice_empresas(c)
            sustentados = _sustentados(c)
            for item in todos:
                _anexar_documento(c, item)
            if estado_q == "confirmado":
                todos = [
                    x for x in todos
                    if not x.get("confirmacao_sem_prova") and x.get("status_exibicao") != "Sem prova da data"
                ]
        except sqlite3.OperationalError:
            return _vazio(request, "As tabelas de catalisadores não estão disponíveis para leitura.")
        except sqlite3.Error:
            return _vazio(request, SITUACAO_TEXTO["ilegivel"])

    if sujeito_q:
        alvo = sujeito_q.lower()
        itens = [
            x
            for x in todos
            if alvo in (x.get("sujeito") or "").lower()
            or alvo in (x.get("ticker") or "").lower()
            or alvo in (x.get("descricao") or "").lower()
        ]
    else:
        itens = todos

    # Quatro blocos executivos no padrão do terminal
    recentes_oc = [x for x in itens if x["estado"] == "ocorrido"][-4:]
    mudou_lista = [
        f'<a href="/catalisadores/{e(x["id"])}">{e(_nome(x))}</a>: '
        f'{e(_desc(x)[:90])} <span class="mudo">· {e(x["intervalo_fmt"])}</span>'
        for x in reversed(recentes_oc)
    ]

    # Revisão substituída ou prazo retirado continua no histórico e na agenda com o
    # selo próprio, mas não conta como evento aberto, próximo ou a investigar.
    abertos = [
        x for x in itens
        if x["estado"] in ("confirmado", "inferido")
        and not x.get("substituido")
        and not x.get("retirado")
        and not x.get("confirmacao_sem_prova")
    ]
    ligados_tese = [x for x in abertos if x["vinculos"]]
    importa_lista = [
        f'<a href="/catalisadores/{e(x["id"])}">{e(_nome(x))}</a> '
        f'({e(x["intervalo_fmt"])}): {e((_impacto(x) or _desc(x))[:95])}'
        for x in ligados_tese[:4]
    ]

    proximos_30 = [
        x
        for x in abertos
        if not x["vencido_sem_confirmacao"]
        and date.fromisoformat(x["data_inicio"]) <= hoje + timedelta(days=30)
    ]
    investigar_lista = [
        f'{e(x["intervalo_fmt"])}: <a href="/catalisadores/{e(x["id"])}">{e(_nome(x))}</a> · '
        f'{e(_desc(x)[:85])}'
        for x in proximos_30[:4]
    ]

    vencidos = [x for x in itens if x["vencido_sem_confirmacao"]]
    n_inf = sum(1 for x in abertos if x["estado"] == "inferido")
    n_conf = sum(1 for x in abertos if x["estado"] == "confirmado")
    n_desc = sum(1 for x in itens if x.get("substituido") or x.get("retirado"))
    n_sem_prova = sum(
        1 for x in itens if x.get("confirmacao_sem_prova") and not x.get("substituido") and not x.get("retirado")
    )
    lacunas_html = (
        f"<p><strong>{len(vencidos)}</strong> vencido(s) sem confirmação oficial; "
        f"{n_inf} inferido(s) por regra declarada; {n_conf} confirmado(s) em documento oficial"
        + (f"; {n_desc} revisão(ões) substituída(s) ou retirada(s), só no histórico" if n_desc else "")
        + (
            f"; {n_sem_prova} registro(s) sem prova da data no documento, fora dos próximos"
            if n_sem_prova
            else ""
        )
        + ".</p>"
    )

    quatro = _blocos(
        _lista(mudou_lista, "Nenhum evento confirmado como ocorrido nesta janela."),
        _lista(importa_lista, "Nenhum catalisador aberto vinculado a tese nesta janela."),
        _lista(investigar_lista, "Nenhum catalisador previsto nos próximos 30 dias."),
        lacunas_html,
    )

    # Opções dos filtros
    est_opts = '<option value="">Todos os estados</option>' + "".join(
        f'<option value="{k}"{" selected" if estado_q == k else ""}>{e(rot)}</option>'
        for k, (rot, _) in ESTADOS_ROTULO.items()
    )
    jan_opts = "".join(
        f'<option value="{k}"{" selected" if janela_q == k else ""}>{e(rot)}</option>'
        for k, rot in JANELAS
    )

    linhas_html = []
    for x in itens:
        rot_est, tom_est = _selo_estado(x)
        selos = _pil(rot_est, tom_est)
        if x["vencido_sem_confirmacao"]:
            selos += " " + _pil("Vencido, sem confirmação", "alerta", "Prazo encerrado sem evidência oficial de ocorrência")
        prec_nota = ""
        if x["precisao"] != "dia" or x["data_inicio"] != x["data_fim"]:
            prec_nota = f'<div class="tr-nota">intervalo · precisão {e(x["precisao"])}</div>'

        origem_txt = ORIGEM_ROTULO.get(x["origem"], x["origem"])
        prova_html = _prova_html(x)
        vinc_html = " ".join(_alvo_html(v, teses_nomes, sustentados, x) for v in x["vinculos"]) or '<span class="mudo">sem vínculo sustentado</span>'
        impacto_txt = _impacto(x)
        impacto_html = f'<div class="tr-nota">{e(impacto_txt)}</div>' if impacto_txt else ""
        tipo_txt = TIPO_ROTULO.get(x["tipo"], x["tipo"])
        hist = f'<div class="tr-nota"><a href="/catalisadores/{e(x["id"])}">histórico</a></div>'

        linhas_html.append(
            f'<tr>'
            f'<td class="tr-nowrap"><b>{e(x["intervalo_fmt"])}</b>{prec_nota}</td>'
            f'<td>{_sujeito_html(x, indice)}</td>'
            f'<td><a href="/catalisadores/{e(x["id"])}">{e(_desc(x))}</a> '
            f'<span class="tr-tk">{e(tipo_txt)}</span>{impacto_html}</td>'
            f'<td>{selos}<div class="tr-nota">{e(origem_txt)}</div></td>'
            f'<td>{prova_html}<div class="tr-nota">{vinc_html}</div>{hist}</td>'
            f'</tr>'
        )

    tabela = (
        '<div class="tabela-rolagem rolavel"><table class="triagem tr-tabela">'
        "<thead><tr><th>Data / janela</th><th>Empresa ou indicador</th><th>Catalisador e impacto</th>"
        "<th>Estado e origem</th><th>Evidência e teses</th></tr></thead>"
        f'<tbody>{"".join(linhas_html)}</tbody></table></div>'
        if linhas_html
        else '<p class="vazio">Nenhum catalisador encontrado com esses filtros.</p>'
    )

    proximos_itens = [
        x for x in abertos
        if not x["vencido_sem_confirmacao"]
        and _data_fim_painel(x) >= hoje
    ]
    if proximos_itens:
        linhas_prox = []
        for x in proximos_itens[:8]:
            rot_est = _selo_estado(x)[0]
            origem_txt = ORIGEM_ROTULO.get(x["origem"], x["origem"])
            linhas_prox.append(
                f'<li><b>{e(x["intervalo_fmt"])}</b> · {e(rot_est)} · {e(origem_txt)} · '
                f'{_sujeito_html(x, indice)} · <a href="/catalisadores/{e(x["id"])}">{e(_desc(x)[:120])}</a> '
                f'· {_prova_html(x)}</li>'
            )
        bloco_prox = (
            '<section class="bloco"><div class="bloco-topo"><h2>Próximos</h2>'
            '<p>Mesma leitura do calendário, já com o filtro desta página. Estado, data e fonte ficam explícitos.</p></div>'
            f'<ul>{"".join(linhas_prox)}</ul></section>'
        )
    else:
        bloco_prox = (
            '<section class="bloco"><div class="bloco-topo"><h2>Próximos</h2></div>'
            '<p class="vazio">Nenhum próximo evento ou prazo nesta leitura. '
            'Se a tese acompanhada ainda não tem data, o calendário diz a lacuna em vez de inventar uma.</p></section>'
        )
    situacao = (leitura or {}).get("situacao") or ""
    texto_sit = SITUACAO_TEXTO.get(situacao, "")
    lacunas_vis = []
    cids_lacuna: set[str] = set()
    for lac in (leitura or {}).get("lacunas") or []:
        if not isinstance(lac, dict):
            continue
        if sujeito_q:
            dono = str(lac.get("sujeito") or "")
            if dono and sujeito_q.lower() not in dono.lower():
                continue
        msg = lac.get("mensagem") or lac.get("tipo")
        if msg:
            lacunas_vis.append(str(msg))
            if lac.get("catalisador"):
                cids_lacuna.add(str(lac["catalisador"]))
    for x in itens:
        if x.get("confirmacao_sem_prova") and not x.get("substituido") and not x.get("retirado"):
            if x["id"] not in cids_lacuna:
                lacunas_vis.append(
                    f"{_nome(x)}: {x['intervalo_fmt']} sem prova da data no documento oficial; fora dos próximos."
                )
                cids_lacuna.add(x["id"])
    lac_html = ""
    if lacunas_vis:
        lac_html = "<ul>" + "".join(f"<li>{e(m)}</li>" for m in lacunas_vis[:6]) + "</ul>"
    bloco_sit = (
        f'<p class="aviso-parcial" role="status">{e(texto_sit)}</p>{lac_html}'
        if texto_sit or lac_html else ""
    )

    corpo = f"""<section class="cabeca"><div><p class="data">Calendário verificável · referência {_dia(hoje)}</p>
<h1>Catalisadores</h1>
<p class="sub">Eventos de IPE/CVM, SEC EDGAR, RI oficial, agenda macro (Copom, IPCA, PIB), teses de gestoras e prazos de falsificadores.
Intervalos preservam a precisão da fonte; prazos vencidos sem documento oficial ficam marcados sem alterar o estado.</p></div></section>
{_nota_sinal()}
{bloco_sit}
{quatro}
{bloco_prox}
<form class="tr-busca" method="get" action="/catalisadores" role="search">
<label for="cat-sujeito">Filtrar por empresa, estado ou janela</label>
<div><input id="cat-sujeito" name="sujeito" value="{e(sujeito_q)}" maxlength="80" placeholder="WEGE3, RENT3, NVDA, ITR, assembleia…">
<select name="estado" aria-label="Estado">{est_opts}</select>
<select name="janela" aria-label="Janela">{jan_opts}</select>
<button type="submit">Filtrar</button></div></form>
<section class="bloco"><div class="bloco-topo"><h2>Agenda ({len(itens)})</h2>
<p>De {_dia(de)} até {_dia(ate)} · ordenado por início da janela.</p></div>{tabela}</section>
{AVISO}"""
    return _pagina(request, "Catalisadores", corpo)


def _citacao_ev(ev: dict) -> str:
    url = ev.get("url")
    url_ok = url and urlsplit(url).scheme in {"http", "https"}
    url_html = (
        f'<a href="{e(url)}" rel="noopener noreferrer" target="_blank">documento original ↗</a>'
        if url_ok
        else "sem URL pública"
    )
    conf = _pil("trecho conferido", "feita") if ev.get("trecho_conferido") else _pil("trecho não conferido", "alerta")
    fonte_txt = FONTE_EV.get(ev.get("fonte", ""), ev.get("fonte", ""))
    trecho = ev.get("trecho") or "(evidência ligada a fato contábil)"
    return (
        f'<figure class="citacao"><blockquote>{e(trecho)}</blockquote><figcaption>{conf} '
        f'<a href="/evidencia/{e(ev["id"])}">{e(ev["id"])}</a> · {e(fonte_txt)} · '
        f'{e(ev.get("localizador") or "")} · publicado {_dia(ev.get("publicado_em"))} · {url_html}</figcaption></figure>'
    )


async def detalhe(request: Request) -> Response:
    cid = request.path_params["id"]
    if not CAT_ID.match(cid):
        return PlainTextResponse("Catalisador inválido.", status_code=400)
    hoje_q = (request.query_params.get("hoje") or "").strip() or None
    try:
        hoje = date.fromisoformat(hoje_q) if hoje_q else hoje_painel()
    except ValueError:
        return PlainTextResponse("Data inválida: use AAAA-MM-DD.", status_code=400)

    with _terminal() as c:
        try:
            if c is None or not gcal.tabelas_existem(c):
                if c is None:
                    caminho = config.home(criar=False) / "terminal" / "terminal.sqlite"
                    motivo = SITUACAO_TEXTO["ilegivel"] if caminho.is_file() else SITUACAO_TEXTO["banco_ausente"]
                else:
                    motivo = SITUACAO_TEXTO["tabelas_ausentes"]
                return _vazio(request, motivo)
            det = gcal.detalhe(c, cid, hoje=hoje)
            teses_nomes = _nomes_teses_gt(c) if det is not None else {}
            indice = _indice_empresas(c) if det is not None else {}
            sustentados = _sustentados(c) if det is not None else {}
            if det is not None:
                _anexar_documento(c, det)
        except sqlite3.OperationalError:
            return _vazio(request, "Calendário de catalisadores temporariamente indisponível.")
        except sqlite3.Error:
            return _vazio(request, SITUACAO_TEXTO["ilegivel"])
        if det is None:
            return _pagina(
                request,
                "Catalisador não encontrado",
                '<p class="tr-voltar"><a href="/catalisadores">← Catalisadores</a></p>'
                '<p class="vazio">Catalisador não encontrado.</p>',
                status=404,
            )

    rot_est, tom_est = _selo_estado(det)
    selos = _pil(rot_est, tom_est)
    if det["vencido_sem_confirmacao"]:
        selos += " " + _pil("Vencido, sem confirmação", "alerta")

    medida_txt = "—"
    if det.get("medida"):
        m = det["medida"]
        try:
            medida_txt = e(Medida.model_validate(m).texto())
        except ValueError:
            medida_txt = f'<code>{e(m["metrica"])} {e(m["operador"])} {e(m["limiar"])}</code>'

    subst_html = "—"
    partes_sub = []
    if det.get("substitui"):
        partes_sub.append(f'substitui <a href="/catalisadores/{e(det["substitui"])}">{e(det["substitui"])}</a>')
    for novo in det.get("substituido_por") or []:
        partes_sub.append(
            f'remarcado para <a href="/catalisadores/{e(novo["id"])}">{e(novo["id"])} '
            f'({e(formatar_intervalo(novo["data_inicio"], novo["data_fim"], novo["precisao"]))})</a>'
        )
    if partes_sub:
        subst_html = " · ".join(partes_sub)

    janela_txt = (
        f'<b>{e(det["intervalo_fmt"])}</b> ({e(det["data_inicio"])} a {e(det["data_fim"])} · precisão {e(det["precisao"])})'
    )
    if det.get("data_painel_inicio") and (
        det.get("data_painel_inicio") != det["data_inicio"] or det.get("data_painel_fim") != det["data_fim"]
    ):
        janela_txt += (
            f'<div class="tr-nota">painel America/Bahia: {e(det["data_painel_inicio"])} a {e(det["data_painel_fim"])}</div>'
        )
    if det.get("instante_origem"):
        janela_txt += f'<div class="tr-nota">instante na fonte: {e(det["instante_origem"])}</div>'
    status_escrito = det.get("status_exibicao") or ESTADOS_ROTULO.get(det["estado"], (det["estado"],))[0]
    meta_itens = [
        ("Empresa / sujeito", _sujeito_html(det, indice)),
        ("Tipo", e(TIPO_ROTULO.get(det["tipo"], det["tipo"]))),
        ("Janela / data", janela_txt),
        ("Estado", f'{selos}<div class="tr-nota">{e(status_escrito)}</div>'),
        ("Origem", e(ORIGEM_ROTULO.get(det["origem"], det["origem"]))),
        ("Documento ou regra", _prova_html(det)),
        ("Impacto esperado", e(_impacto(det) or "—")),
        ("Medida verificável", medida_txt),
        ("Remarcações", subst_html),
        ("Registrado por", f'{e(det["autor"])} em {quando(det["registrado_em"])}'),
    ]
    meta_dl = '<dl class="tr-dl">' + "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in meta_itens) + "</dl>"

    evs_html = "".join(_citacao_ev(ev) for ev in (det.get("evidencias_detalhe") or {}).values())
    if not evs_html:
        evs_html = '<p class="mudo">Sem evidência textual anexada (catalisador inferido por prazo regulatório ou checagem de falsificador).</p>'

    vinc_lista = [
        _alvo_html(v, teses_nomes, sustentados, det) + f' <span class="mudo">· por {e(v["autor"])}</span>'
        for v in det["vinculos"]
    ]

    def _ev_cel(ev_id: str | None) -> str:
        if not ev_id:
            return "—"
        return f'<a class="tr-ev" href="/evidencia/{e(ev_id)}">{e(ev_id[:8])}</a>'

    evs_detalhe = det.get("evidencias_detalhe") or {}
    hist_rows = "".join(
        f'<tr><td>#{h["id"]}</td>'
        f'<td>{_pil(*_selo_historico_estado(det, h, evs_detalhe))}</td>'
        f'<td class="tr-nowrap">{quando(h["ts"])}</td>'
        f'<td>{_ev_cel(h.get("evidencia"))}</td>'
        f'<td>{e(h.get("nota") or "—")}</td>'
        f'<td>{e(h["autor"])}</td></tr>'
        for h in det["historico_estados"]
    )
    hist_tabela = (
        '<div class="tabela-rolagem rolavel"><table class="triagem tr-tabela">'
        "<thead><tr><th>#</th><th>Estado</th><th>Quando</th><th>Evidência</th><th>Nota</th><th>Autor</th></tr></thead>"
        f"<tbody>{hist_rows}</tbody></table></div>"
    )
    rev_rows = []
    for rev in det.get("historico_revisoes") or []:
        tipo = REV_ROTULO.get(rev.get("tipo_transicao") or "", rev.get("tipo_transicao") or "—")
        ant = rev.get("catalisador_anterior")
        novo = rev.get("catalisador_novo")
        ant_html = f'<a href="/catalisadores/{e(ant)}">{e(ant)}</a>' if ant else "—"
        novo_html = f'<a href="/catalisadores/{e(novo)}">{e(novo)}</a>' if novo else "—"
        rev_rows.append(
            f'<tr><td>{e(tipo)}</td><td>{quando(rev.get("ts"))}</td><td>{e(rev.get("publicado_em") or "—")}</td>'
            f'<td>{ant_html}</td><td>{novo_html}</td><td>{_ev_cel(rev.get("evidencia"))}</td>'
            f'<td>{e(rev.get("nota") or "—")}</td></tr>'
        )
    if rev_rows:
        rev_tabela = (
            '<div class="tabela-rolagem rolavel"><table class="triagem tr-tabela">'
            "<thead><tr><th>Revisão</th><th>Quando</th><th>Publicado</th><th>Anterior</th><th>Vigente</th>"
            "<th>Evidência</th><th>Nota</th></tr></thead>"
            f'<tbody>{"".join(rev_rows)}</tbody></table></div>'
        )
    else:
        rev_tabela = '<p class="mudo">Nenhuma revisão de data, cancelamento ou retirada além do histórico de estados.</p>'

    ident_cab = _ident_cabecalho(det, indice)
    corpo = f"""<p class="tr-voltar"><a href="/catalisadores">← Catalisadores</a></p>
<section class="cabeca"><div><p class="data">Catalisador {e(cid)} · {e(det["intervalo_fmt"])} · {e(ident_cab)}</p>
<h1>{e(_desc(det))}</h1><p>{selos}</p></div></section>
{_nota_sinal()}
<section class="bloco"><div class="bloco-topo"><h2>Detalhes</h2></div>{meta_dl}</section>
<section class="bloco"><div class="bloco-topo"><h2>Evidências</h2><p>Documentos e trechos literais que sustentam este catalisador.</p></div>{evs_html}</section>
<section class="bloco"><div class="bloco-topo"><h2>Teses e temas vinculados</h2></div>{_lista(vinc_lista, "Nenhum vínculo sustentado.")}</section>
<section class="bloco"><div class="bloco-topo"><h2>Histórico de revisões</h2><p>Remarcações, cancelamentos e prazos retirados continuam consultáveis.</p></div>{rev_tabela}</section>
<section class="bloco"><div class="bloco-topo"><h2>Histórico de estados</h2><p>Só de acréscimo: cada confirmação, ocorrência ou invalidação entra como linha nova.</p></div>{hist_tabela}</section>
{AVISO}"""
    return _pagina(request, f"Catalisador · {det.get('ticker') or cid}", corpo)
