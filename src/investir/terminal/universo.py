"""Universo BR (CVM/B3) e EUA (SEC), classificação e busca FTS5.

Atualiza cada país em uma transação, sem apagar emissores ou enriquecimento.
Ausência num retrato válido é sinalizada (não prova deslistagem definitiva).
Os bytes das fontes ficam no armazém de artefatos da pesquisa.
"""

import csv
import io
import json
import math
import re
import sqlite3
import zipfile
from datetime import date, timedelta

from ..pesquisa import artefatos, cvm, sec
from ..pesquisa import fatos as F
from .banco import agora, gravar
from .consulta import carregar_vocabulario, normalizar

SEC_TICKERS = "https://www.sec.gov/files/company_tickers_exchange.json"
FCA = "https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/FCA/DADOS/fca_cia_aberta_{ano}.zip"
BOLSAS_EUA = {"Nasdaq", "NYSE"}
MIN_FRACAO_LISTAGEM = 0.8
PORTE_DESCRITIVO = "Descritivo (frames SEC; não point-in-time)"


class ErroUniverso(ValueError):
    """Motivo fixo e seguro para registro operacional (não inclui payloads)."""


def _faixas(sic_lista):
    for faixa in sic_lista:
        a, _, b = faixa.partition("-")
        yield int(a), int(b or a)


def sic_valido(sic):
    return bool(re.fullmatch(r"[0-9]{4}", str(sic)) and str(sic) != "0000")


def _texto(valor):
    return isinstance(valor, str) and bool(valor.strip())


def _mercado_valido(valor):
    return _texto(valor) and normalizar(valor) not in {"-", "", "n/a", "na", "nao classificado", "outros"}


def setor_canonico(vocab, *, cvm_setor: str | None = None, mercado: str | None = None, sic: str | None = None):
    """Mercado tem precedência global sobre CVM (que é ampla); SIC para EUA."""
    if _mercado_valido(mercado):
        return next((nome for nome, s in vocab.setores.items() if mercado in s.mercado), None)
    alvo_cvm = normalizar(cvm_setor or "")
    for nome, s in vocab.setores.items():
        if alvo_cvm and any(normalizar(t) in alvo_cvm for t in s.cvm):
            return nome
        if sic_valido(sic) and any(a <= int(sic) <= b for a, b in _faixas(s.sic)):
            return nome
    return None


def porte(vocab, receita: float | None, moeda: str | None) -> str | None:
    limites = vocab.porte.get(moeda or "")
    if (not isinstance(receita, (int, float)) or isinstance(receita, bool)
            or not math.isfinite(receita) or receita < 0 or not limites):
        return None
    for nome in ("micro", "pequena", "media", "grande"):
        if receita < limites[nome]:
            return nome
    return "mega"


def _setor(linha, vocab):
    mercado, cvm_setor, sic = (linha.get(k) for k in ("mercado_setor", "cvm_setor", "sic"))
    if linha.get("setor") in vocab.setores:
        return linha["setor"], linha.get("setor_fonte") or "Classificação informada"
    setor = setor_canonico(vocab, cvm_setor=cvm_setor, mercado=mercado, sic=sic)
    if _mercado_valido(mercado):
        return setor, f"Fundamentus (mercado.sqlite): {mercado}"
    if _texto(cvm_setor):
        return setor, f"CVM SETOR_ATIV (incerto; classificação ampla): {cvm_setor}"
    if sic_valido(sic):
        return setor, f"SEC SIC {sic}"
    return None, None


def _nivel_setor(fonte):
    if (fonte or "").startswith(("Fundamentus", "SEC SIC", "Classificação informada")):
        return 2
    return 1 if fonte else 0


def _validar_listagem(pais, linhas, anteriores):
    if not linhas:
        raise ErroUniverso("Listagem vazia; última base válida preservada.")
    prefixo = "cvm:" if pais == "BR" else "sec:"
    ids = set()
    tickers = set()
    for l in linhas:
        if (not isinstance(l, dict) or not all(_texto(l.get(k)) for k in ("id", "ticker", "nome"))
                or not re.fullmatch(prefixo + r"[0-9]+", l["id"])
                or l["id"] in ids
                or not isinstance(l.get("tickers") or [l["ticker"]], list)
                or not all(_texto(t) for t in (l.get("tickers") or [l["ticker"]]))):
            raise ErroUniverso("Listagem com linhas inválidas ou emissores duplicados.")
        codigos = set(l.get("tickers") or [l["ticker"]]) | {l["ticker"]}
        if tickers & codigos:
            raise ErroUniverso("Listagem com o mesmo ticker associado a emissores distintos.")
        tickers.update(codigos)
        ids.add(l["id"])
    if len(ids & anteriores) < MIN_FRACAO_LISTAGEM * len(anteriores):
        raise ErroUniverso("Listagem anômala: perda ou troca de mais de 20% dos emissores ativos.")
    return ids


def carregar(c, pais: str, linhas: list[dict], fonte: str, vocab=None) -> int:
    """Upsert de retrato validado. Mantém valores válidos e marca ausências sem apagar histórico."""
    vocab = vocab or carregar_vocabulario()
    if pais not in {"BR", "US"}:
        raise ValueError("País inválido.")
    ts = agora()
    with gravar(c):
        anterior = {r["id"]: dict(r) for r in c.execute("SELECT * FROM universo WHERE pais=?", (pais,))}
        ativos = {id_ for id_, r in anterior.items() if not r["ausente_desde"]}
        ids = _validar_listagem(pais, linhas, ativos)
        for l in linhas:
            velho = anterior.get(l["id"], {})
            setor, setor_fonte = _setor(l, vocab)
            # Não substituir uma classificação específica pela ampla da CVM,
            # nem por ausência de dado. Mercado explícito pode corrigir a CVM.
            nivel_anterior = _nivel_setor(velho.get("setor_fonte"))
            if (velho.get("setor") or velho.get("setor_fonte")) and (
                _nivel_setor(setor_fonte) < nivel_anterior
                or (velho.get("setor") and not setor)
                or not setor_fonte
            ):
                setor, setor_fonte = velho["setor"], velho["setor_fonte"]
            sic = str(l["sic"]) if sic_valido(l.get("sic")) else velho.get("sic")
            receita, moeda, ref = (l.get(k) for k in ("receita", "moeda", "receita_ref"))
            periodo = l.get("receita_periodo")
            porte_ = porte(vocab, receita, moeda)
            tipo = l.get("porte_tipo") or ("descritivo" if pais == "US" else "dfp")
            if not porte_ or (velho.get("porte") and l.get("receita_parcial")) or (velho.get("receita_periodo") and
                              (not periodo or periodo < velho["receita_periodo"])):
                receita, moeda, ref, periodo, porte_, tipo = (
                    velho.get(k) for k in ("receita", "moeda", "receita_ref", "receita_periodo", "porte", "porte_tipo"))
            registro = {
                "id": l["id"], "ticker": l["ticker"], "tickers": json.dumps(l.get("tickers") or [l["ticker"]]),
                "nome": l["nome"], "pais": pais, "bolsa": l.get("bolsa") or velho.get("bolsa"),
                "setor": setor, "setor_fonte": setor_fonte, "sic": sic if sic_valido(sic) else None,
                "receita": receita, "moeda": moeda or l.get("moeda"), "receita_ref": ref, "porte": porte_,
                "porte_tipo": tipo if porte_ else None, "receita_periodo": periodo,
                "liquidez_brl": l.get("liquidez_brl") if l.get("liquidez_brl") is not None else velho.get("liquidez_brl"),
                "fonte": fonte, "carregado_em": ts, "ausente_desde": None,
                "sic_em": ts if sic_valido(l.get("sic")) else velho.get("sic_em"),
                "sic_tentado_em": velho.get("sic_tentado_em"),
            }
            campos = ",".join(registro)
            valores = ",".join(":" + k for k in registro)
            updates = ",".join(f"{k}=excluded.{k}" for k in registro if k != "id")
            c.execute(f"INSERT INTO universo({campos}) VALUES ({valores}) ON CONFLICT(id) DO UPDATE SET {updates}",
                      registro)
        c.executemany("UPDATE universo SET ausente_desde=? WHERE id=?", ((ts, id_) for id_ in ativos - ids))
        c.execute("INSERT INTO universo_cargas(ts, pais, n, fonte) VALUES (?,?,?,?)", (ts, pais, len(linhas), fonte))
        reindexar_fts(c)
    return len(linhas)


def reindexar_fts(c) -> int:
    with gravar(c):
        apelidos: dict[str, list[str]] = {}
        for r in c.execute("SELECT n.emissor, n.nome, a.apelido FROM nos n LEFT JOIN nos_apelidos a ON a.no=n.id "
                           "WHERE n.emissor IS NOT NULL"):
            apelidos.setdefault(r["emissor"], []).extend(x for x in (r["nome"], r["apelido"]) if x)
        c.execute("DELETE FROM universo_fts")
        linhas = c.execute("SELECT id, nome, tickers, setor, setor_fonte FROM universo WHERE ausente_desde IS NULL").fetchall()
        c.executemany("INSERT INTO universo_fts(id, nome, ticker, setor, apelidos) VALUES (?,?,?,?,?)", (
            (r["id"], r["nome"], " ".join(json.loads(r["tickers"])),
             " ".join(x for x in (r["setor"], r["setor_fonte"]) if x),
             " ".join(sorted(set(apelidos.get(r["id"], []))))) for r in linhas))
    return len(linhas)


def receita_anual(c_pesq, emissor: str, em: date) -> tuple[float | None, str | None, str | None]:
    anuais = F.anuais(c_pesq, emissor, "receita", em) if c_pesq is not None else []
    if not anuais:
        return None, None, None
    f = anuais[-1]
    return f.valor, f.id, f.fim


def _fonte(c, sha):
    r = c.execute("SELECT url, coletado_em FROM artefatos WHERE sha256=?", (sha,)).fetchone()
    return f"{r['url']} sha256:{sha} (coletado em {r['coletado_em']})"


# ------------------------------------------------------------------ BR
def _csv_zip(bruto: bytes, sufixo: str):
    with zipfile.ZipFile(io.BytesIO(bruto)) as z:
        nome = next((n for n in z.namelist() if n.endswith(sufixo)), None)
        if nome is None:
            raise ErroUniverso("FCA sem tabela de valores mobiliários.")
        rd = csv.DictReader(io.StringIO(z.read(nome).decode("latin-1")), delimiter=";")
        if not {"Codigo_Negociacao", "Valor_Mobiliario", "Data_Fim_Negociacao", "Mercado",
                "CNPJ_Companhia"}.issubset(rd.fieldnames or []):
            raise ErroUniverso("FCA com colunas inesperadas.")
        return list(rd)


def _cnpj(s):
    return re.sub(r"\D", "", s or "")


def linhas_br(c_pesq, ano: int | None = None, mercado=None, em: date | None = None) -> tuple[list[dict], str]:
    """Companhias ativas da CVM com ação listada na B3 (FCA, valores mobiliários)."""
    em = em or date.today()
    ano = ano or em.year
    cad = cvm.cadastro(c_pesq)
    if not cad or not all(cd.isdigit() and _texto(d.get("nome"))
                          and _texto(d.get("situacao")) for cd, d in cad.items()):
        raise ErroUniverso("Cadastro CVM vazio ou anômalo.")
    por_cnpj = {cnpj: cd for cd, d in cad.items()
                if d.get("situacao") == "ATIVO" and (cnpj := _cnpj(d.get("cnpj")))}
    if not por_cnpj:
        raise ErroUniverso("Cadastro CVM vazio ou anômalo.")
    url = FCA.format(ano=ano)
    sha_fca = artefatos.obter(c_pesq, url, "cvm", max_idade=timedelta(days=7))
    vms = _csv_zip(artefatos.ler(c_pesq, sha_fca), f"valor_mobiliario_{ano}.csv")
    tickers: dict[str, set] = {}
    for v in vms:
        if None in v or any(x is None for x in v.values()):
            raise ErroUniverso("FCA com linha malformada.")
        cod = (v.get("Codigo_Negociacao") or "").strip().upper()
        if not re.fullmatch(r"[A-Z]{4}\d{1,2}", cod) or "Ações" not in v["Valor_Mobiliario"]:
            continue
        if v["Data_Fim_Negociacao"].strip() or v["Mercado"] != "Bolsa":
            continue
        cnpj_vm = _cnpj(v["CNPJ_Companhia"])
        cd = por_cnpj.get(cnpj_vm) if cnpj_vm else None
        if cd:
            tickers.setdefault(cd, set()).add(cod)
    mercado_info = _mercado(mercado)
    linhas = []
    for cd, ts in sorted(tickers.items(), key=lambda x: int(x[0])):
        d = cad[cd]
        ordenados = sorted(ts, key=lambda t: (-(mercado_info.get(t, {}).get("liq") or 0), t))
        principal = ordenados[0]
        info = mercado_info.get(principal, {})
        # Usa a classificação também de outra classe de ação quando a principal não a tem.
        setor_mercado = next((mercado_info[t]["setor"] for t in ordenados
                              if t in mercado_info and _mercado_valido(mercado_info[t]["setor"])), None)
        receita, ref, periodo = receita_anual(c_pesq, f"cvm:{cd}", em)
        linhas.append({"id": f"cvm:{cd}", "ticker": principal, "tickers": ordenados, "nome": d["nome"], "bolsa": "B3",
                       "cvm_setor": d.get("setor"), "mercado_setor": setor_mercado, "receita": receita,
                       "moeda": "BRL", "receita_ref": ref, "receita_periodo": periodo, "liquidez_brl": info.get("liq")})
    fonte = f"{_fonte(c_pesq, next(iter(cad.values()))['sha'])} + {_fonte(c_pesq, sha_fca)}"
    return linhas, fonte


def _mercado(caminho) -> dict:
    from ..mercado import base as mb

    try:
        m = mb.abrir_leitura(caminho)
    except (OSError, sqlite3.Error):
        return {}
    if m is None:
        return {}
    try:
        return {r["ticker"]: {"setor": r["setor"], "liq": r["liq"]} for r in m.execute(
            "SELECT a.ticker, a.setor, (SELECT t.volume_fin_med_60d FROM tecnico t WHERE t.ticker=a.ticker "
            "ORDER BY t.data DESC LIMIT 1) AS liq FROM ativos a WHERE a.classe='acao'")}
    except sqlite3.Error:  # mercado.sqlite incompleto não impede o universo
        return {}
    finally:
        m.close()


# ------------------------------------------------------------------ EUA
def linhas_eua(c_pesq, ano_receita: int | None = None, em: date | None = None,
               *, avisos: list[str] | None = None) -> tuple[list[dict], str]:
    """Listagem Nasdaq/NYSE por CIK. Frames são descritivos (sem data de arquivamento)."""
    em = em or date.today()
    sha = artefatos.obter(c_pesq, SEC_TICKERS, "sec", max_idade=timedelta(days=7))
    dado = json.loads(artefatos.ler(c_pesq, sha))
    if not isinstance(dado, dict):
        raise ErroUniverso("Índice SEC com JSON inesperado.")
    campos = dado.get("fields")
    if (not isinstance(campos, list) or not all(isinstance(x, str) for x in campos)
            or len(set(campos)) != len(campos) or not {"exchange", "ticker", "cik", "name"}.issubset(campos)
            or not isinstance(dado.get("data"), list)):
        raise ErroUniverso("Índice SEC com campos inesperados.")
    por_cik: dict[str, dict] = {}
    for linha in dado["data"]:
        if not isinstance(linha, list) or len(linha) != len(campos):
            raise ErroUniverso("Índice SEC com linhas malformadas.")
        r = dict(zip(campos, linha))
        if r["exchange"] not in BOLSAS_EUA:
            continue
        if not all(_texto(r[k]) for k in ("ticker", "name")) or not str(r["cik"]).isdigit() or int(r["cik"]) <= 0:
            raise ErroUniverso("Índice SEC com emissor inválido.")
        cik = sec.cik10(r["cik"])
        d = por_cik.setdefault(cik, {"id": f"sec:{cik}", "ticker": r["ticker"], "tickers": [], "nome": r["name"],
                                     "bolsa": r["exchange"], "moeda": "USD"})
        if r["ticker"] not in d["tickers"]:
            d["tickers"].append(r["ticker"])
    if not por_cik:
        raise ErroUniverso("Listagem SEC vazia; última base válida preservada.")
    ano = ano_receita or em.year - 1
    receitas: dict[str, tuple[float, str]] = {}
    parcial = False
    for tag in ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax"):
        try:
            sha_f, linhas = sec.frame(c_pesq, tag, f"CY{ano}")
            if (not isinstance(linhas, list) or not linhas or not all(
                isinstance(l, dict) and str(l.get("cik")).isdigit() and int(l["cik"]) > 0
                and isinstance(l.get("val"), (int, float)) and not isinstance(l["val"], bool)
                and math.isfinite(l["val"]) for l in linhas
            )):
                raise ErroUniverso("Frame vazio ou anômalo.")
        except (RuntimeError, ValueError, TypeError, KeyError, AttributeError, OSError):
            parcial = True
            if avisos is not None:
                avisos.append(f"Frame {tag} CY{ano} indisponível ou anômalo; porte anterior preservado quando disponível.")
            continue
        for l in linhas:
            cik = sec.cik10(l["cik"])
            if l["val"] >= 0 and (cik not in receitas or l["val"] > receitas[cik][0]):
                receitas[cik] = (float(l["val"]), f"sec:frame {tag} CY{ano} {sha_f} {l.get('accn', '')}")
    for cik, d in por_cik.items():
        if cik in receitas:
            d["receita"], d["receita_ref"] = receitas[cik]
            d.update(receita_periodo=f"{ano}-12-31", porte_tipo="descritivo", receita_parcial=parcial)
    if not (por_cik.keys() & receitas.keys()) and avisos is not None:
        avisos.append("Frames sem receita dos emissores listados; porte anterior preservado quando disponível.")
    return sorted(por_cik.values(), key=lambda d: d["id"]), _fonte(c_pesq, sha)


def lote_sic(c, c_pesq, limite: int = 200, ids: list[str] | None = None) -> dict:
    """Somente SIC ausente/inválido; sem expiração de SIC válido por enquanto.

    Rotaciona tentativas sem sucesso (não bloqueiam a fila inteira), limita o lote
    e usa a cadência compartilhada via artefatos. Em indisponibilidade interrompe o lote.
    """
    if limite < 1:
        raise ValueError("Limite SIC deve ser positivo.")
    vocab = carregar_vocabulario()
    sql = """SELECT id,sic FROM universo WHERE pais='US' AND ausente_desde IS NULL"""
    args: tuple = ()
    if ids is not None:
        sql += f" AND id IN ({','.join('?' * len(ids))})"
        args = tuple(ids)
    pend = [r["id"] for r in c.execute(sql + " ORDER BY sic_tentado_em, receita IS NULL, receita DESC,id", args)
            if not sic_valido(r["sic"])]
    n = tentadas = falhas = 0
    for id_ in pend[:limite]:
        cik = id_.split(":", 1)[1]
        # Pode haver uma carga concorrente manual; não consulta SIC já preenchido.
        atual = c.execute("SELECT sic,ausente_desde FROM universo WHERE id=?", (id_,)).fetchone()
        if atual is None or atual["ausente_desde"] or sic_valido(atual["sic"]):
            continue
        tentadas += 1
        with c:
            c.execute("UPDATE universo SET sic_tentado_em=? WHERE id=?", (agora(), id_))
        try:
            sha = artefatos.obter(c_pesq, sec.SUBMISSIONS.format(cik=cik), "sec", max_idade=timedelta(days=7))
            sub = json.loads(artefatos.ler(c_pesq, sha))
            if (not isinstance(sub, dict) or not sic_valido(sub.get("sic"))
                    or ("cik" in sub and str(sub["cik"]).lstrip("0") != cik.lstrip("0"))):
                raise ErroUniverso("SIC ausente ou resposta inesperada.")
        except RuntimeError as exc:
            falhas += 1
            # Um emissor sem submissions (404) não torna os demais
            # indisponíveis. Em 429/403/5xx/transporte, adia o restante.
            if "Resposta HTTP 404." in str(exc):
                continue
            break
        except (ValueError, KeyError, OSError, TypeError):
            falhas += 1
            continue
        sic = str(sub["sic"])
        setor = setor_canonico(vocab, sic=sic)
        descricao = sub.get("sicDescription")
        fonte = f"SEC SIC {sic}" + (f": {descricao}" if _texto(descricao) else "")
        with gravar(c):
            atual = c.execute("SELECT sic,ausente_desde FROM universo WHERE id=?", (id_,)).fetchone()
            if atual is None or atual["ausente_desde"] or sic_valido(atual["sic"]):
                continue
            c.execute("""UPDATE universo SET sic=?, sic_em=?, setor=coalesce(?,setor),
                         setor_fonte=CASE WHEN ? IS NOT NULL OR setor IS NULL THEN ? ELSE setor_fonte END WHERE id=?""",
                      (sic, agora(), setor, setor, fonte, id_))
            n += 1
    if n:
        reindexar_fts(c)
    restantes = sum(not sic_valido(r["sic"]) for r in c.execute(sql, args))
    return {"preenchidos": n, "tentados": tentadas, "falhas": falhas, "pendentes": restantes, "limite": limite}


def preencher_sic(c, c_pesq, limite: int = 200, ids: list[str] | None = None) -> int:
    return lote_sic(c, c_pesq, limite, ids)["preenchidos"]


def contagem(c) -> dict:
    """Cobertura de emissores ativos; leitura compatível com base anterior à migração."""
    out = {}
    for r in c.execute("SELECT * FROM universo"):
        r = dict(r)
        v = out.setdefault(r["pais"], dict(n=0, com_setor=0, com_porte=0, com_sic=0, ausentes=0,
                                          setor_incerto=0, porte_descritivo=0, sic_em=None))
        if r.get("ausente_desde"):
            v["ausentes"] += 1
            continue
        v["n"] += 1
        v["com_setor"] += bool(r["setor"])
        v["com_porte"] += bool(r["porte"])
        v["com_sic"] += sic_valido(r["sic"])
        v["setor_incerto"] += bool(r["setor"] and _nivel_setor(r["setor_fonte"]) < 2)
        v["porte_descritivo"] += bool(r["porte"] and r["pais"] == "US")
        if sic_valido(r["sic"]) and r.get("sic_em") and (v["sic_em"] is None or r["sic_em"] > v["sic_em"]):
            v["sic_em"] = r["sic_em"]
    return out
