"""Eventos das companhias a partir dos dados abertos da CVM (sem chave, sem raspagem).

- IPE (documentos eventuais): edital de convocação de assembleia traz a data da assembleia em
  Data_Referencia; é data confirmada por documento. O "Calendário de Eventos Corporativos" anual vira
  um link para o PDF oficial da empresa.
- ITR e DFP: DT_RECEB diz quando cada resultado foi entregue. A data do próximo resultado é estimada
  pelo mesmo trimestre do ano anterior (as empresas repetem o calendário com poucos dias de diferença).
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections import defaultdict
from datetime import date, timedelta

import httpx

CVM = "https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/"
UA = {"User-Agent": "Mozilla/5.0 (investir; uso pessoal)"}

TRIMESTRE = {"03-31": "1º trimestre", "06-30": "2º trimestre", "09-30": "3º trimestre", "12-31": "ano (4º trimestre)"}


def cliente() -> httpx.Client:
    return httpx.Client(timeout=180, headers=UA, follow_redirects=True)


def csv_do_zip(conteudo: bytes, nome_exato: str) -> list[dict]:
    with zipfile.ZipFile(io.BytesIO(conteudo)) as z:
        nome = next((n for n in z.namelist() if n.lower() == nome_exato.lower()), None)
        if nome is None:
            nome = next(n for n in z.namelist() if nome_exato.split(".")[0].lower() in n.lower())
        texto = z.read(nome).decode("latin-1")
    return list(csv.DictReader(io.StringIO(texto), delimiter=";"))


def baixar(cli: httpx.Client, caminho: str) -> bytes | None:
    r = cli.get(CVM + caminho)
    if r.status_code == 404 or not r.content.startswith(b"PK"):
        return None
    r.raise_for_status()
    return r.content


def _norm(s: str) -> str:
    return " ".join((s or "").strip().lower().split())


def _cnpj(s: str) -> str:
    return re.sub(r"\D", "", s or "")


def _data(s: str) -> date | None:
    try:
        return date.fromisoformat((s or "").strip()[:10])
    except ValueError:
        return None


# ---------- IPE: assembleias e calendário ----------

def assembleias(linhas: list[dict], desde: date) -> list[dict]:
    """Edital de convocação -> evento confirmado na data da assembleia. Reapresentações (versões novas)
    do mesmo protocolo sobrescrevem a anterior pela chave."""
    out = {}
    for l in linhas:
        cat, esp = _norm(l.get("Categoria", "")), _norm(l.get("Especie", ""))
        if not cat.startswith("assembleia") or "convoca" not in esp and "edital" not in esp:
            continue
        quando = _data(l.get("Data_Referencia", ""))
        if not quando or quando < desde or quando > desde + timedelta(days=730):
            continue  # data absurda na fonte (ex.: 3026) fica fora
        tipo_ag = (l.get("Tipo") or "").strip() or "Assembleia"
        cnpj = _cnpj(l.get("CNPJ_Companhia", ""))
        assunto = "; ".join(x.strip() for x in (l.get("Assunto") or "").split("||") if x.strip())
        chave = f"ag:{cnpj}:{quando}:{tipo_ag}"
        out[chave] = {
            "chave": chave, "tipo": "assembleia", "cnpj": cnpj, "empresa": (l.get("Nome_Companhia") or "").strip(),
            "titulo": f"{tipo_ag}" + (f": {assunto}" if assunto else ""), "data": quando.isoformat(), "confirmada": True,
            "fonte": "CVM (IPE, edital de convocação)", "url": (l.get("Link_Download") or "").strip(),
            "detalhe": {"entregue_em": (l.get("Data_Entrega") or "")[:10], "assunto": assunto, "tipo_ag": tipo_ag},
        }
    return list(out.values())


def calendarios(linhas: list[dict]) -> list[dict]:
    """O calendário anual de eventos corporativos de cada empresa (PDF oficial), o mais recente."""
    out: dict[str, dict] = {}
    for l in linhas:
        if "calend" not in _norm(l.get("Categoria", "")):
            continue
        cnpj = _cnpj(l.get("CNPJ_Companhia", ""))
        entrega = (l.get("Data_Entrega") or "")[:10]
        if cnpj in out and out[cnpj]["data"] >= entrega:
            continue
        out[cnpj] = {
            "chave": f"cal:{cnpj}", "tipo": "calendario", "cnpj": cnpj, "empresa": (l.get("Nome_Companhia") or "").strip(),
            "titulo": "Calendário anual de eventos corporativos", "data": entrega, "confirmada": True,
            "fonte": "CVM (IPE)", "url": (l.get("Link_Download") or "").strip(),
            "detalhe": {"referencia": (l.get("Data_Referencia") or "")[:10]},
        }
    return list(out.values())


# ---------- ITR/DFP: datas de resultado ----------

def entregas(linhas: list[dict]) -> dict[tuple[str, str], tuple[date, str, str]]:
    """(cnpj, DT_REFER) -> (primeira DT_RECEB, empresa, link). Reapresentações não contam como data."""
    out: dict[tuple[str, str], tuple[date, str, str]] = {}
    for l in linhas:
        cnpj, ref = _cnpj(l.get("CNPJ_CIA", "")), (l.get("DT_REFER") or "")[:10]
        rec = _data(l.get("DT_RECEB", ""))
        if not cnpj or not ref or not rec:
            continue
        atual = out.get((cnpj, ref))
        if atual is None or rec < atual[0]:
            out[(cnpj, ref)] = (rec, (l.get("DENOM_CIA") or "").strip(), (l.get("LINK_DOC") or "").strip())
    return out


def _mesmo_dia(d: date, ano: int) -> date:
    try:
        alvo = d.replace(year=ano)
    except ValueError:
        alvo = d.replace(year=ano, day=28)
    # Empresas tendem a manter o dia da semana: ajusta para o mesmo dia útil mais próximo.
    delta = (d.weekday() - alvo.weekday()) % 7
    if delta > 3:
        delta -= 7
    alvo += timedelta(days=delta)
    while alvo.weekday() >= 5:
        alvo += timedelta(days=1)
    return alvo


def resultados(ent: dict[tuple[str, str], tuple[date, str, str]], hoje: date, horizonte: int = 150,
               passado: int = 30) -> list[dict]:
    """Próximos resultados estimados pelo ano anterior, e os entregues nos últimos `passado` dias."""
    por_cnpj: dict[str, dict[str, tuple[date, str, str]]] = defaultdict(dict)
    for (cnpj, ref), v in ent.items():
        por_cnpj[cnpj][ref] = v
    out = []
    for cnpj, refs in por_cnpj.items():
        for ref, (rec, nome, link) in refs.items():
            if hoje - timedelta(days=passado) <= rec <= hoje:
                out.append({
                    "chave": f"res:{cnpj}:{ref}", "tipo": "resultado", "cnpj": cnpj, "empresa": nome,
                    "titulo": f"Resultado do {TRIMESTRE.get(ref[5:], ref)} de {ref[:4]} entregue",
                    "data": rec.isoformat(), "confirmada": True, "fonte": "CVM (ITR/DFP)", "url": link,
                    "detalhe": {"referencia": ref, "entregue": True},
                })
            # Projeta o mesmo período do ano seguinte, se ainda não foi entregue.
            prox_ref = f"{int(ref[:4]) + 1}{ref[4:]}"
            if prox_ref in refs:
                continue
            estimada = _mesmo_dia(rec, rec.year + 1)
            # Quem entregou atrasado no ano passado não serve de calendário (prazo da CVM: 45 dias no ITR, 3 meses na DFP).
            if (estimada - date.fromisoformat(prox_ref)).days > 100:
                continue
            if hoje <= estimada <= hoje + timedelta(days=horizonte):
                out.append({
                    "chave": f"res:{cnpj}:{prox_ref}", "tipo": "resultado", "cnpj": cnpj, "empresa": nome,
                    "titulo": f"Resultado do {TRIMESTRE.get(prox_ref[5:], prox_ref)} de {prox_ref[:4]}",
                    "data": estimada.isoformat(), "confirmada": False, "fonte": "Estimativa pela entrega do ano anterior (CVM ITR/DFP)",
                    "url": link, "detalhe": {"referencia": prox_ref, "ano_anterior": rec.isoformat()},
                })
    return out


def coletar(hoje: date | None = None, cli: httpx.Client | None = None) -> tuple[list[dict], list[str]]:
    hoje = hoje or date.today()
    cli = cli or cliente()
    eventos, erros = [], []
    for ano in (hoje.year, hoje.year - 1):
        try:
            z = baixar(cli, f"IPE/DADOS/ipe_cia_aberta_{ano}.zip")
            if z:
                linhas = csv_do_zip(z, f"ipe_cia_aberta_{ano}.csv")
                eventos += assembleias(linhas, hoje - timedelta(days=30))
                if ano == hoje.year:
                    eventos += calendarios(linhas)
        except Exception as e:  # uma fonte fora do ar não derruba as outras
            erros.append(f"ipe {ano}: {e!r}"[:200])
    ent: dict = {}
    for ano in (hoje.year - 1, hoje.year):
        for doc in ("ITR", "DFP"):
            try:
                z = baixar(cli, f"{doc}/DADOS/{doc.lower()}_cia_aberta_{ano}.zip")
                if z:
                    ent |= entregas(csv_do_zip(z, f"{doc.lower()}_cia_aberta_{ano}.csv"))
            except Exception as e:
                erros.append(f"{doc} {ano}: {e!r}"[:200])
    eventos += resultados(ent, hoje)
    return eventos, erros
