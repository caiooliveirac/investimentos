"""Universo BR (CVM/B3) e EUA (SEC) com setor canônico, porte e índice FTS5.

A tabela `universo` é cache reconstruível: cada carga substitui as linhas do país e fica registrada em
`universo_cargas` com a fonte (URL + sha256 do artefato). Os bytes das fontes ficam no armazém de
artefatos da pesquisa (`pesquisa/artefatos.py`).
"""

import csv
import io
import json
import re
import zipfile
from datetime import date, timedelta

from ..pesquisa import artefatos, cvm, sec
from ..pesquisa import fatos as F
from .banco import agora
from .consulta import carregar_vocabulario, normalizar

SEC_TICKERS = "https://www.sec.gov/files/company_tickers_exchange.json"
FCA = "https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/FCA/DADOS/fca_cia_aberta_{ano}.zip"
BOLSAS_EUA = {"Nasdaq", "NYSE"}


def _faixas(sic_lista):
    for faixa in sic_lista:
        a, _, b = faixa.partition("-")
        yield int(a), int(b or a)


def setor_canonico(vocab, *, cvm_setor: str | None = None, mercado: str | None = None, sic: str | None = None):
    """Primeiro setor do vocabulário cuja classificação oficial bate. Ordem do TOML decide empates."""
    alvo_cvm = normalizar(cvm_setor or "")
    for nome, s in vocab.setores.items():
        if mercado and mercado in s.mercado:
            return nome
        if alvo_cvm and any(normalizar(t) in alvo_cvm for t in s.cvm):
            return nome
        if sic and sic.isdigit() and any(a <= int(sic) <= b for a, b in _faixas(s.sic)):
            return nome
    return None


def porte(vocab, receita: float | None, moeda: str | None) -> str | None:
    limites = vocab.porte.get(moeda or "")
    if receita is None or not limites:
        return None
    for nome in ("micro", "pequena", "media", "grande"):
        if receita < limites[nome]:
            return nome
    return "mega"


def carregar(c, pais: str, linhas: list[dict], fonte: str, vocab=None) -> int:
    """Substitui as linhas de um país. Cada linha: id, ticker, nome e campos opcionais da tabela."""
    vocab = vocab or carregar_vocabulario()
    ts = agora()
    with c:
        c.execute("DELETE FROM universo WHERE pais=?", (pais,))
        for l in linhas:
            setor = l.get("setor") or setor_canonico(vocab, cvm_setor=l.get("cvm_setor"), mercado=l.get("mercado_setor"),
                                                     sic=l.get("sic"))
            c.execute(
                """INSERT OR REPLACE INTO universo(id, ticker, tickers, nome, pais, bolsa, setor, setor_fonte, sic, receita,
                   moeda, receita_ref, porte, liquidez_brl, fonte, carregado_em)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (l["id"], l["ticker"], json.dumps(l.get("tickers") or [l["ticker"]]), l["nome"], pais, l.get("bolsa"),
                 setor, l.get("setor_fonte") or l.get("cvm_setor") or l.get("mercado_setor"), l.get("sic"),
                 l.get("receita"), l.get("moeda"), l.get("receita_ref"), porte(vocab, l.get("receita"), l.get("moeda")),
                 l.get("liquidez_brl"), fonte, ts),
            )
        c.execute("INSERT INTO universo_cargas(ts, pais, n, fonte) VALUES (?,?,?,?)", (ts, pais, len(linhas), fonte))
    reindexar_fts(c)
    return len(linhas)


def reindexar_fts(c) -> int:
    apelidos: dict[str, list[str]] = {}
    for r in c.execute("SELECT n.emissor, n.nome, a.apelido FROM nos n LEFT JOIN nos_apelidos a ON a.no=n.id "
                       "WHERE n.emissor IS NOT NULL"):
        apelidos.setdefault(r["emissor"], []).extend(x for x in (r["nome"], r["apelido"]) if x)
    with c:
        c.execute("DELETE FROM universo_fts")
        linhas = c.execute("SELECT id, nome, tickers, setor, setor_fonte FROM universo").fetchall()
        for r in linhas:
            c.execute("INSERT INTO universo_fts(id, nome, ticker, setor, apelidos) VALUES (?,?,?,?,?)",
                      (r["id"], r["nome"], " ".join(json.loads(r["tickers"])),
                       " ".join(x for x in (r["setor"], r["setor_fonte"]) if x),
                       " ".join(sorted(set(apelidos.get(r["id"], []))))))
    return len(linhas)


def receita_anual(c_pesq, emissor: str, em: date) -> tuple[float | None, str | None]:
    anuais = F.anuais(c_pesq, emissor, "receita", em) if c_pesq is not None else []
    if not anuais:
        return None, None
    f = anuais[-1]
    return f.valor, f.id


# ------------------------------------------------------------------ BR
def _csv_zip(bruto: bytes, sufixo: str):
    with zipfile.ZipFile(io.BytesIO(bruto)) as z:
        nome = next(n for n in z.namelist() if n.endswith(sufixo))
        return list(csv.DictReader(io.StringIO(z.read(nome).decode("latin-1")), delimiter=";"))


def _cnpj(s):
    return re.sub(r"\D", "", s or "")


def linhas_br(c_pesq, ano: int | None = None, mercado=None, em: date | None = None) -> tuple[list[dict], str]:
    """Companhias ativas da CVM com ação listada na B3 (FCA, valores mobiliários).

    Setor: SETOR_ATIV do cadastro CVM (e o do Fundamentus quando `mercado.sqlite` existir).
    Porte: receita do último DFP anual já ingerido em `pesquisa.sqlite` (sem ele, porte fica vazio = lacuna).
    """
    em = em or date.today()
    ano = ano or em.year
    cad = cvm.cadastro(c_pesq)
    url = FCA.format(ano=ano)
    sha_fca = artefatos.obter(c_pesq, url, "cvm", max_idade=timedelta(days=7))
    vms = _csv_zip(artefatos.ler(c_pesq, sha_fca), f"valor_mobiliario_{ano}.csv")
    por_cnpj = {_cnpj(d["cnpj"]): cd for cd, d in cad.items() if d.get("situacao") == "ATIVO"}
    tickers: dict[str, set] = {}
    for v in vms:
        cod = (v.get("Codigo_Negociacao") or "").strip().upper()
        if not re.fullmatch(r"[A-Z]{4}\d{1,2}", cod) or v.get("Valor_Mobiliario", "").find("Ações") < 0:
            continue
        if (v.get("Data_Fim_Negociacao") or "").strip() or (v.get("Mercado") or "") != "Bolsa":
            continue
        cd = por_cnpj.get(_cnpj(v["CNPJ_Companhia"]))
        if cd:
            tickers.setdefault(cd, set()).add(cod)
    mercado_info = _mercado(mercado)
    linhas = []
    for cd, ts in sorted(tickers.items(), key=lambda x: int(x[0])):
        d = cad[cd]
        ordenados = sorted(ts, key=lambda t: (-(mercado_info.get(t, {}).get("liq") or 0), t))
        principal = ordenados[0]
        info = mercado_info.get(principal, {})
        receita, ref = receita_anual(c_pesq, f"cvm:{cd}", em)
        linhas.append({"id": f"cvm:{cd}", "ticker": principal, "tickers": ordenados, "nome": d["nome"], "bolsa": "B3",
                       "cvm_setor": d.get("setor"), "mercado_setor": info.get("setor"), "receita": receita,
                       "moeda": "BRL", "receita_ref": ref, "liquidez_brl": info.get("liq")})
    fonte = f"cvm:cad_cia_aberta {cad[next(iter(cad))]['sha'][:12]} + {url} {sha_fca[:12]}" if cad else url
    return linhas, fonte


def _mercado(caminho) -> dict:
    from ..mercado import base as mb

    m = mb.abrir_leitura(caminho)
    if m is None:
        return {}
    try:
        return {r["ticker"]: {"setor": r["setor"], "liq": r["liq"]} for r in m.execute(
            "SELECT a.ticker, a.setor, (SELECT t.volume_fin_med_60d FROM tecnico t WHERE t.ticker=a.ticker "
            "ORDER BY t.data DESC LIMIT 1) AS liq FROM ativos a WHERE a.classe='acao'")}
    except Exception:  # noqa: BLE001 — mercado.sqlite incompleto não impede o universo
        return {}
    finally:
        m.close()


# ------------------------------------------------------------------ EUA
def linhas_eua(c_pesq, ano_receita: int | None = None, em: date | None = None) -> tuple[list[dict], str]:
    """Emissores Nasdaq/NYSE do `company_tickers_exchange.json` da SEC, um por CIK.

    Porte: frame XBRL `Revenues`/`RevenueFromContract…` do ano civil (corte transversal da SEC). Frames não
    trazem data de arquivamento, então o porte é descritivo, não point-in-time (registrado em `receita_ref`).
    """
    em = em or date.today()
    sha = artefatos.obter(c_pesq, SEC_TICKERS, "sec", max_idade=timedelta(days=7))
    dado = json.loads(artefatos.ler(c_pesq, sha))
    campos = dado["fields"]
    por_cik: dict[str, dict] = {}
    for linha in dado["data"]:
        r = dict(zip(campos, linha))
        if r.get("exchange") not in BOLSAS_EUA or not r.get("ticker"):
            continue
        cik = sec.cik10(r["cik"])
        d = por_cik.setdefault(cik, {"id": f"sec:{cik}", "ticker": r["ticker"], "tickers": [], "nome": r["name"],
                                     "bolsa": r["exchange"], "moeda": "USD"})
        d["tickers"].append(r["ticker"])
    ano = ano_receita or em.year - 1
    receitas: dict[str, tuple[float, str]] = {}
    for tag in ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax"):
        try:
            sha_f, linhas = sec.frame(c_pesq, tag, f"CY{ano}")
        except RuntimeError:
            continue
        for l in linhas:
            cik = sec.cik10(l["cik"])
            if cik not in receitas or l["val"] > receitas[cik][0]:
                receitas[cik] = (float(l["val"]), f"sec:frame {tag} CY{ano} {sha_f[:12]} {l.get('accn', '')}")
    for cik, d in por_cik.items():
        if cik in receitas:
            d["receita"], d["receita_ref"] = receitas[cik]
    return sorted(por_cik.values(), key=lambda d: d["id"]), f"{SEC_TICKERS} {sha[:12]}"


def preencher_sic(c, c_pesq, limite: int = 200, ids: list[str] | None = None) -> int:
    """Grava SIC e setor dos emissores EUA que ainda não têm, pelos `submissions` da SEC (ritmo do artefatos).

    Prioriza os de maior receita. Idempotente: roda de novo até completar.
    """
    vocab = carregar_vocabulario()
    sql = "SELECT id FROM universo WHERE pais='US' AND sic IS NULL"
    args: tuple = ()
    if ids:
        sql += f" AND id IN ({','.join('?' * len(ids))})"
        args = tuple(ids)
    pend = [r["id"] for r in c.execute(sql + " ORDER BY receita IS NULL, receita DESC, id LIMIT ?", (*args, limite))]
    n = 0
    for id_ in pend:
        cik = id_.split(":", 1)[1]
        try:
            sha = artefatos.obter(c_pesq, sec.SUBMISSIONS.format(cik=cik), "sec", max_idade=timedelta(days=90))
            sub = json.loads(artefatos.ler(c_pesq, sha))
        except (RuntimeError, ValueError):
            continue
        sic = str(sub.get("sic") or "") or "0000"
        setor = setor_canonico(vocab, sic=sic)
        with c:
            c.execute("UPDATE universo SET sic=?, setor=?, setor_fonte=? WHERE id=?",
                      (sic, setor, sub.get("sicDescription") or "", id_))
        n += 1
    reindexar_fts(c)
    return n


def contagem(c) -> dict:
    return {r["pais"]: {"n": r["n"], "com_setor": r["com_setor"], "com_porte": r["com_porte"]} for r in c.execute(
        "SELECT pais, COUNT(*) n, COUNT(setor) com_setor, COUNT(porte) com_porte FROM universo GROUP BY pais")}
