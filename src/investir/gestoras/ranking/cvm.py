"""Ingestão de dados públicos da CVM para o ranking histórico (ADR 004 §4.4).

Fontes:
  - INF_DIARIO: anuais HIST (2000–2020) e mensais (2021-01 em diante), nos dois layouts (pré e pós-RCVM 175)
  - Cadastro: `registro_fundo_classe.zip` (fundo, classe, subclasse) e `cad_fi.csv` (legado, com cancelados)
  - CDA: `cda_fi_AAAAMM.zip` (BLC_2 para verificação de vínculos master/feeder)

Respeita o `Crawl-Delay: 10` do robots.txt da CVM (sequencial, configurável para 0 nos testes offline).
Mantém cache local com proveniência por SHA-256 na tabela `arquivos` (só acréscimo).
"""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import re
import sqlite3
import statistics
import time
import zipfile
from collections import defaultdict
from datetime import UTC, date, datetime
from pathlib import Path

import httpx

from ...radar import cda as radar_cda
from ...radar.base import sem_acento
from . import deduplicacao as D
from .banco import cache_dir
from .veiculos import (
    BENCHMARK_PADRAO,
    VeiculosRegistro,
    carregar_modelo,
    escolher_referencia,
    so_digitos,
    veiculo_id,
)

log = logging.getLogger("investir.gestoras.ranking.cvm")

CVM_BASE = "https://dados.cvm.gov.br/dados/FI"
INF_MENSAL_URL = f"{CVM_BASE}/DOC/INF_DIARIO/DADOS/inf_diario_fi_{{ym}}.zip"
INF_HIST_URL = f"{CVM_BASE}/DOC/INF_DIARIO/DADOS/HIST/inf_diario_fi_{{ano}}.zip"
CAD_RCVM175_URL = f"{CVM_BASE}/CAD/DADOS/registro_fundo_classe.zip"
CAD_LEGADO_URL = f"{CVM_BASE}/CAD/DADOS/cad_fi.csv"
CDA_INDEX_URL = f"{CVM_BASE}/DOC/CDA/DADOS/"
CDA_ZIP_URL = f"{CVM_BASE}/DOC/CDA/DADOS/cda_fi_{{ym}}.zip"

UA_CVM = {"User-Agent": "investir-pessoal/0.1 (leitura de dados publicos CVM; uso pessoal)"}
PAUSA_PADRAO_S = 10.0

_ultimo_download_monotonic: float | None = None


def _aguardar_cvm(pausa_s: float) -> None:
    global _ultimo_download_monotonic
    if pausa_s <= 0:
        return
    agora = time.monotonic()
    if _ultimo_download_monotonic is not None:
        falta = pausa_s - (agora - _ultimo_download_monotonic)
        if falta > 0:
            time.sleep(falta)
    _ultimo_download_monotonic = time.monotonic()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_arquivo(p: Path) -> str:
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _num_opt(s: str | None) -> float | None:
    t = (s or "").strip()
    if not t:
        return None
    try:
        return float(t.replace(",", "."))
    except ValueError:
        return None


def _int_opt(s: str | None) -> int | None:
    v = _num_opt(s)
    return int(round(v)) if v is not None else None


def _normalizar_ym(s: str) -> str:
    d = re.sub(r"\D", "", s)
    if len(d) != 6:
        raise ValueError(f"competência inválida (esperado AAAA-MM ou AAAAMM): {s!r}")
    return f"{d[:4]}-{d[4:6]}"


def _meses_entre(desde: str, ate: str) -> list[str]:
    ini = _normalizar_ym(desde)
    fim = _normalizar_ym(ate)
    a, m = int(ini[:4]), int(ini[5:7])
    af, mf = int(fim[:4]), int(fim[5:7])
    out: list[str] = []
    while (a, m) <= (af, mf):
        out.append(f"{a:04d}-{m:02d}")
        if m == 12:
            a, m = a + 1, 1
        else:
            m += 1
    return out


def _pasta_cvm() -> Path:
    d = cache_dir() / "cvm"
    d.mkdir(parents=True, exist_ok=True)
    return d


def baixar_cvm(
    cli: httpx.Client | None,
    url: str,
    nome_arquivo: str,
    *,
    pausa_s: float = PAUSA_PADRAO_S,
    forcar: bool = False,
) -> Path | None:
    """Baixa arquivo público da CVM para o cache local respeitando Crawl-Delay.

    Se o arquivo já existe em cache e `forcar=False`, reutiliza sem acessar a rede.
    Com `forcar=True`, verifica HEAD/GET e substitui atomicamente se mudou.
    """
    dest = _pasta_cvm() / nome_arquivo
    if dest.exists() and not forcar:
        return dest
    if cli is None:
        return dest if dest.exists() else None

    if forcar and dest.exists():
        _aguardar_cvm(pausa_s)
        try:
            h = cli.head(url, headers=UA_CVM, timeout=60)
            tam = int(h.headers.get("content-length") or -1)
            if h.status_code == 200 and tam > 0 and dest.stat().st_size == tam:
                return dest
        except httpx.HTTPError:
            pass

    _aguardar_cvm(pausa_s)
    tmp = dest.with_suffix(dest.suffix + ".parcial")
    try:
        with cli.stream("GET", url, headers=UA_CVM, timeout=180) as r:
            if r.status_code == 404:
                return None
            r.raise_for_status()
            with tmp.open("wb") as f:
                for bloco in r.iter_bytes(1 << 20):
                    f.write(bloco)
        tmp.replace(dest)
        return dest
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def registrar_arquivo(
    c: sqlite3.Connection,
    sha256: str,
    url: str,
    competencia: str,
    n_bytes: int,
    linhas_lidas: int,
) -> bool:
    """Insere linha de proveniência em `arquivos` (só acréscimo). Retorna True se é hash novo."""
    cur = c.execute(
        "INSERT OR IGNORE INTO arquivos (sha256, url, competencia, baixado_em, bytes, linhas_lidas) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (sha256, url, competencia, datetime.now(UTC).isoformat(), n_bytes, linhas_lidas),
    )
    return cur.rowcount > 0


def ler_blc2_master_feeder(conteudo_zip: bytes | Path) -> dict[str, tuple[str, float, str]]:
    """Lê o BLC_2 de um ZIP da CDA e devolve `{cnpj_feeder: (cnpj_master_principal, valor, nome_master)}`.

    Considera apenas a maior posição em cota de fundo/classe (`CNPJ_FUNDO_CLASSE_COTA`).
    """
    zf = zipfile.ZipFile(conteudo_zip if isinstance(conteudo_zip, Path) else io.BytesIO(conteudo_zip))
    membro = next((n for n in zf.namelist() if "BLC_2" in n.upper() and n.lower().endswith(".csv")), None)
    if membro is None:
        return {}
    melhor: dict[str, tuple[str, float, str]] = {}
    with zf.open(membro) as f:
        for row in csv.DictReader(io.TextIOWrapper(f, encoding="latin-1", newline=""), delimiter=";"):
            fc = so_digitos(row.get("CNPJ_FUNDO_CLASSE") or row.get("CNPJ_FUNDO"))
            mc = so_digitos(row.get("CNPJ_FUNDO_CLASSE_COTA"))
            val = _num_opt(row.get("VL_MERC_POS_FINAL")) or 0.0
            if len(fc) != 14 or len(mc) != 14 or fc == mc or val <= 0:
                continue
            atual = melhor.get(fc)
            if atual is None or val > atual[1]:
                nm = (row.get("NM_FUNDO_CLASSE_SUBCLASSE_COTA") or "").strip()
                melhor[fc] = (mc, val, nm)
    return melhor


def _inferir_mandato_cadastro(classe: str, anbima: str, nome: str) -> str | None:
    """Infere mandato a partir do cadastro CVM/ANBIMA para fundos descobertos via cadastro (sobrevivência)."""
    cl = sem_acento(classe or "")
    anb = sem_acento(anbima or "")
    nm = sem_acento(nome or "")
    eh_acoes = "ACOES" in cl or "ACOES" in anb or "FIA" in nm
    eh_multi = "MULTIMERCADO" in cl or "MULTIMERCADO" in anb
    if not (eh_acoes or eh_multi):
        return None
    if "LONG SHORT" in nm or "L/S" in anb or "EQUITY HEDGE" in nm:
        return "long_short"
    if "LONG BIAS" in nm or "LONG-BIAS" in nm or "TOTAL RETURN" in nm:
        return "long_bias"
    if eh_acoes:
        return "long_only"
    return "macro"


def _eh_aberto_sobrevivencia(nome: str, exclusivo: str, publico: str, papel: str) -> bool:
    if papel == "master":
        return False
    if (exclusivo or "").strip().upper() == "S":
        return False
    pub = sem_acento(publico or "")
    if "PROFISSIONAL" in pub or "EXCLUSIVO" in pub:
        return False
    nm = sem_acento(nome or "")
    proibidos = ("PREV", "PREVIDENC", "FIFE", "EXCLUSIVO", "MASTER", "SEGURO", "ADVISORY", "CREDITO", "RENDA FIXA", "INFRA", "FMP")
    return not any(p in nm for p in proibidos)


def _mediana_cotistas_12m(c: sqlite3.Connection, vid: str) -> float | None:
    rows = c.execute(
        "SELECT cotistas FROM cotas WHERE veiculo = ? AND cotistas IS NOT NULL "
        "AND dia >= date((SELECT COALESCE(MAX(dia), '1900-01-01') FROM cotas WHERE veiculo = ?), '-365 days')",
        (vid, vid),
    ).fetchall()
    vals = [float(r["cotistas"]) for r in rows if r["cotistas"] is not None and r["cotistas"] >= 0]
    return float(statistics.median(vals)) if vals else None


def ler_cadastro_rcvm175(conteudo_zip: bytes | Path) -> tuple[dict[str, dict], dict[str, dict], dict[str, list[dict]]]:
    """Lê `registro_fundo_classe.zip` -> `(fundos_por_id, classes_por_cnpj14, subclasses_por_id_classe)`."""
    zf = zipfile.ZipFile(conteudo_zip if isinstance(conteudo_zip, Path) else io.BytesIO(conteudo_zip))
    fundos: dict[str, dict] = {}
    classes: dict[str, dict] = {}
    subclasses: dict[str, list[dict]] = defaultdict(list)

    if "registro_fundo.csv" in zf.namelist():
        with zf.open("registro_fundo.csv") as f:
            for r in csv.DictReader(io.TextIOWrapper(f, encoding="latin-1", newline=""), delimiter=";"):
                fundos[r.get("ID_Registro_Fundo", "")] = r

    if "registro_classe.csv" in zf.namelist():
        with zf.open("registro_classe.csv") as f:
            for r in csv.DictReader(io.TextIOWrapper(f, encoding="latin-1", newline=""), delimiter=";"):
                cn = so_digitos(r.get("CNPJ_Classe"))
                if len(cn) == 14:
                    classes[cn] = r

    if "registro_subclasse.csv" in zf.namelist():
        with zf.open("registro_subclasse.csv") as f:
            for r in csv.DictReader(io.TextIOWrapper(f, encoding="latin-1", newline=""), delimiter=";"):
                subclasses[r.get("ID_Registro_Classe", "")].append(r)

    return fundos, classes, dict(subclasses)


def ler_cadastro_legado(conteudo: bytes | Path) -> list[dict]:
    """Lê `cad_fi.csv` (cadastro legado, contendo todos os fundos cancelados e datas originais)."""
    if isinstance(conteudo, Path):
        raw = conteudo.read_bytes()
    else:
        raw = conteudo
    with io.BytesIO(raw) as b:
        return list(csv.DictReader(io.TextIOWrapper(b, encoding="latin-1", newline=""), delimiter=";"))


def _resolver_cda_para_cadastro(
    cli: httpx.Client | None,
    *,
    cda_mes: str | None = None,
    cda_zip: Path | None = None,
    pausa_s: float = PAUSA_PADRAO_S,
) -> tuple[Path | None, str]:
    if cda_zip is not None and cda_zip.exists():
        m = re.search(r"cda_fi_(\d{6})\.zip$", cda_zip.name)
        return cda_zip, (f"{m.group(1)[:4]}-{m.group(1)[4:]}" if m else "cda")
    pasta = _pasta_cvm()
    if cda_mes:
        ym6 = re.sub(r"\D", "", cda_mes)
        p = baixar_cvm(cli, CDA_ZIP_URL.format(ym=ym6), f"cda_fi_{ym6}.zip", pausa_s=pausa_s)
        return p, f"{ym6[:4]}-{ym6[4:]}"
    locais = sorted(pasta.glob("cda_fi_*.zip"))
    if locais:
        por_mes = {m.group(1): p for p in locais if (m := re.search(r"cda_fi_(\d{6})\.zip$", p.name))}
        tamanhos = {mes: t for mes, p in por_mes.items() if (t := radar_cda.tamanho_blc4(p)) > 0}
        completos = radar_cda.meses_completos(tamanhos)
        if completos:
            esc = completos[-1]
            return por_mes[esc], f"{esc[:4]}-{esc[4:]}"
    if cli is None:
        return None, ""
    _aguardar_cvm(pausa_s)
    idx = cli.get(CDA_INDEX_URL, headers=UA_CVM, timeout=60)
    idx.raise_for_status()
    meses = radar_cda.meses_disponiveis(idx.text)[-4:]
    por_mes_dl: dict[str, Path] = {}
    for m6 in meses:
        p = baixar_cvm(cli, CDA_ZIP_URL.format(ym=m6), f"cda_fi_{m6}.zip", pausa_s=pausa_s)
        if p:
            por_mes_dl[m6] = p
    tamanhos = {mes: t for mes, p in por_mes_dl.items() if (t := radar_cda.tamanho_blc4(p)) > 0}
    completos = radar_cda.meses_completos(tamanhos)
    if not completos:
        return None, ""
    esc = completos[-1]
    return por_mes_dl[esc], f"{esc[:4]}-{esc[4:]}"


def atualizar_cadastro(
    c: sqlite3.Connection,
    cli: httpx.Client | None,
    *,
    pausa_s: float = PAUSA_PADRAO_S,
    cda_mes: str | None = None,
    cda_zip: Path | None = None,
    caminho_veiculos: Path | None = None,
    forcar: bool = False,
) -> dict:
    """Atualiza tabelas `veiculos` e `eventos_equipe` a partir de `veiculos.json` + cadastro CVM + CDA BLC_2.

    Contrato ADR 004 §4.8: `atualizar_cadastro(c, cli) -> dict`.
    Inclui todas as classes de ações e multimercado geridas pelas gestoras do registro, inclusive canceladas.
    """
    reg: VeiculosRegistro = carregar_modelo(caminho_veiculos)

    p_reg = baixar_cvm(cli, CAD_RCVM175_URL, "registro_fundo_classe.zip", pausa_s=pausa_s, forcar=forcar)
    p_leg = baixar_cvm(cli, CAD_LEGADO_URL, "cad_fi.csv", pausa_s=pausa_s, forcar=forcar)
    p_cda, comp_cda = _resolver_cda_para_cadastro(cli, cda_mes=cda_mes, cda_zip=cda_zip, pausa_s=pausa_s)

    fundos_175: dict[str, dict] = {}
    classes_175: dict[str, dict] = {}
    subclasses_175: dict[str, list[dict]] = {}
    hoje_comp = date.today().strftime("%Y-%m")

    if p_reg and p_reg.exists():
        fundos_175, classes_175, subclasses_175 = ler_cadastro_rcvm175(p_reg)
        registrar_arquivo(
            c,
            _sha256_arquivo(p_reg),
            CAD_RCVM175_URL,
            f"cadastro-175:{hoje_comp}",
            p_reg.stat().st_size,
            len(classes_175),
        )

    legado_rows: list[dict] = []
    legado_por_cnpj: dict[str, dict] = {}
    legado_inicio_por_cnpj: dict[str, str] = {}
    if p_leg and p_leg.exists():
        legado_rows = ler_cadastro_legado(p_leg)
        registrar_arquivo(
            c,
            _sha256_arquivo(p_leg),
            CAD_LEGADO_URL,
            f"cadastro-legado:{hoje_comp}",
            p_leg.stat().st_size,
            len(legado_rows),
        )

        def _chave_legado(row: dict) -> tuple[int, int, str]:
            sit = sem_acento(row.get("SIT") or "")
            ativo = 1 if ("CANCEL" not in sit and not (row.get("DT_CANCEL") or "").strip()) else 0
            tp = (row.get("TP_FUNDO") or "").strip().upper()
            peso_tp = 2 if tp == "FI" else (1 if tp in ("FIF", "FITVM", "FACFIF") else 0)
            dt_canc = (row.get("DT_CANCEL") or "").strip()
            return (ativo, peso_tp, dt_canc)

        for r in legado_rows:
            cn = so_digitos(r.get("CNPJ_FUNDO"))
            if len(cn) != 14:
                continue
            ini_r = (r.get("DT_INI_ATIV") or r.get("DT_CONST") or "").strip()
            if ini_r:
                ini_ant = legado_inicio_por_cnpj.get(cn)
                if ini_ant is None or ini_r < ini_ant:
                    legado_inicio_por_cnpj[cn] = ini_r
            atual = legado_por_cnpj.get(cn)
            if atual is None or _chave_legado(r) > _chave_legado(atual):
                legado_por_cnpj[cn] = r

    blc2: dict[str, tuple[str, float, str]] = {}
    if p_cda and p_cda.exists():
        blc2 = ler_blc2_master_feeder(p_cda)
        registrar_arquivo(
            c,
            _sha256_arquivo(p_cda),
            CDA_ZIP_URL.format(ym=comp_cda.replace("-", "")),
            f"cda-blc2:{comp_cda}",
            p_cda.stat().st_size,
            len(blc2),
        )

    # Preservar emenda_em já descoberta em execuções anteriores de atualizar_cotas
    emendas_anteriores = {
        r["id"]: r["emenda_em"]
        for r in c.execute("SELECT id, emenda_em FROM veiculos WHERE emenda_em IS NOT NULL")
    }

    # Mapear gestor CNPJ -> slug
    cnpj_gestor_para_slug: dict[str, str] = {}
    for g in reg.gestores:
        for gc in g.cnpjs_gestor:
            cnpj_gestor_para_slug[gc] = g.slug

    # Conjuntos de controle para deduplicação master/feeder
    masters_conhecidos: set[str] = set()
    # CNPJ (master, feeder ou classe) de veiculos.json -> estratégia viva; None quando ambíguo (issue #161)
    master_para_estrategia: dict[str, str | None] = {}
    gestora_da_estrategia: dict[str, str] = {e.id: e.gestora for e in reg.estrategias}
    gestor_por_veiculo: dict[str, str] = {}
    vinculados_blc2: list[dict] = []
    veiculos_registrados: set[str] = set()

    def _mapear_estrategia(cnpj: str | None, est_id: str) -> None:
        if not cnpj:
            return
        atual = master_para_estrategia.get(cnpj, est_id)
        master_para_estrategia[cnpj] = est_id if atual == est_id else None
    divergencias_blc2: list[dict] = []
    linhas_veiculos: list[tuple] = []

    for est in reg.estrategias:
        candidatos_ref: list[dict] = []
        enriquecidos: list[tuple] = []
        for v in est.veiculos:
            vid = v.id
            veiculos_registrados.add(vid)
            if v.papel == "master":
                masters_conhecidos.add(v.cnpj_classe)
            if v.master:
                masters_conhecidos.add(v.master)

            c_rec = classes_175.get(v.cnpj_classe)
            f_rec = fundos_175.get(c_rec["ID_Registro_Fundo"]) if c_rec else None
            leg = legado_por_cnpj.get(v.cnpj_classe)

            gc_v = so_digitos(f_rec.get("CPF_CNPJ_Gestor")) if f_rec else ""
            if not gc_v and leg:
                gc_v = so_digitos(leg.get("CPF_CNPJ_GESTOR"))
            if len(gc_v) == 14:
                gestor_por_veiculo[vid] = gc_v

            cnpj_fundo = so_digitos(f_rec.get("CNPJ_Fundo")) if f_rec else (v.cnpj_classe if leg else None)
            nome = v.nome or (c_rec.get("Denominacao_Social") if c_rec else None) or (leg.get("DENOM_SOCIAL") if leg else vid)
            if c_rec is not None:
                # Cadastro RCVM 175 é a fonte de verdade para situação e cancelamento;
                # nunca herda DT_CANCEL de 2000/2005 (FMIA-CL/FITVM/FIF) do cad_fi.csv legado.
                situacao = (c_rec.get("Situacao") or (f_rec.get("Situacao") if f_rec else "") or "").strip() or None
                cancelado_em = ((f_rec.get("Data_Cancelamento") if f_rec else "") or "").strip() or None
            else:
                situacao = ((leg.get("SIT") if leg else "") or "").strip() or None
                cancelado_em = ((leg.get("DT_CANCEL") if leg else "") or "").strip() or None
            # Data de início real: constituição do fundo (ou início atividade no legado), não data de adaptação RCVM 175
            inicio_cad = (
                ((f_rec.get("Data_Constituicao") if f_rec else "") or "").strip()
                or legado_inicio_por_cnpj.get(v.cnpj_classe)
                or ((c_rec.get("Data_Inicio") if c_rec else "") or "").strip()
                or None
            )

            # Conferência do vínculo master/feeder contra BLC_2 da CDA
            master_final = v.master
            if v.papel == "feeder" and v.cnpj_classe in blc2:
                m_cda = blc2[v.cnpj_classe][0]
                if master_final and master_final != m_cda:
                    divergencias_blc2.append({
                        "veiculo": vid,
                        "master_json": master_final,
                        "master_blc2": m_cda,
                        "nome_blc2": blc2[v.cnpj_classe][2],
                    })
                elif not master_final:
                    master_final = m_cda
                    masters_conhecidos.add(m_cda)
            _mapear_estrategia(v.cnpj_classe, est.id)
            _mapear_estrategia(v.master, est.id)
            _mapear_estrategia(master_final, est.id)

            pub = v.publico_alvo or (c_rec.get("Publico_Alvo") if c_rec else None) or (leg.get("PUBLICO_ALVO") if leg else None)
            candidatos_ref.append({
                "id": vid,
                "papel": v.papel,
                "referencia": v.referencia,
                "referencia_motivo": v.referencia_motivo,
                "restrito": v.restrito,
                "publico_alvo": pub,
                "nome": nome,
                "inicio_cadastro": inicio_cad,
                "mediana_cotistas_12m": _mediana_cotistas_12m(c, vid),
            })
            enriquecidos.append((
                vid, est.id, est.gestora, cnpj_fundo, v.cnpj_classe, v.id_subclasse, nome,
                est.mandato, est.benchmark, v.papel, master_final, situacao, inicio_cad,
                cancelado_em, v.antecessora, v.antecessora_fonte, emendas_anteriores.get(vid), "veiculos.json",
            ))

        ref_id, regra_ref = escolher_referencia(candidatos_ref)
        for item in enriquecidos:
            vid = item[0]
            eh_ref = 1 if vid == ref_id else 0
            regra_v = regra_ref if eh_ref else None
            linhas_veiculos.append((
                item[0], item[1], item[2], item[3], item[4], item[5], item[6],
                item[7], item[8], item[9], item[10], eh_ref, regra_v,
                item[11], item[12], item[13], item[14], item[15], item[16], item[17],
            ))

    # Universo complementar do cadastro (inclusive fundos cancelados, ADR 004 §4.7)
    adicionados_cadastro = 0
    cancelados_cadastro = 0

    def _estrategia_por_blc2(cn: str, papel: str, slug: str) -> tuple[str | None, str | None]:
        """Feeder cujo master (BLC_2) pertence a uma estratégia viva da mesma gestora -> (estratégia, master)."""
        if papel != "feeder" or cn not in blc2:
            return None, None
        m_cda = blc2[cn][0]
        est_v = master_para_estrategia.get(m_cda)
        if est_v and gestora_da_estrategia.get(est_v) == slug:
            return est_v, m_cda
        return None, m_cda

    # 1) Classes ativas/canceladas no registro RCVM 175
    for cn, c_rec in classes_175.items():
        vid = veiculo_id(cn, "")
        if vid in veiculos_registrados:
            continue
        f_rec = fundos_175.get(c_rec.get("ID_Registro_Fundo", ""))
        if not f_rec:
            continue
        gc = so_digitos(f_rec.get("CPF_CNPJ_Gestor"))
        slug = cnpj_gestor_para_slug.get(gc)
        if not slug:
            continue
        nome = (c_rec.get("Denominacao_Social") or "").strip()
        mandato = _inferir_mandato_cadastro(c_rec.get("Classificacao", ""), c_rec.get("Classificacao_Anbima", ""), nome)
        if mandato is None:
            continue
        eh_cotas = (c_rec.get("Classe_Cotas") or "").strip().upper() == "S"
        eh_master = "MASTER" in sem_acento(nome)
        papel = "feeder" if eh_cotas else ("master" if eh_master else "independente")
        est_blc2, master_cda = _estrategia_por_blc2(cn, papel, slug)
        situacao = (c_rec.get("Situacao") or "").strip()
        cancelado_em = (f_rec.get("Data_Cancelamento") or "").strip() or None
        inicio_cad = f_rec.get("Data_Constituicao") or c_rec.get("Data_Constituicao") or c_rec.get("Data_Inicio") or None
        # Não duplica feeders de masters já cobertos por veiculos.json
        eh_cancelado = bool(cancelado_em) or "CANCEL" in sem_acento(situacao)
        aberto_surv = (
            eh_cancelado
            and master_cda not in masters_conhecidos
            and _eh_aberto_sobrevivencia(nome, c_rec.get("Exclusivo", ""), c_rec.get("Publico_Alvo", ""), papel)
        )
        est_id = f"{slug}/encerrado-{cn}" if aberto_surv else f"{slug}/cadastro-{cn}"
        eh_ref = 1 if aberto_surv else 0
        regra_ref = "cadastro: estrategia encerrada (sobrevivencia)" if aberto_surv else None
        if est_blc2:
            # Feeder de master já mapeado na mesma gestora: é a estratégia viva, nunca uma estratégia nova
            est_id, eh_ref = est_blc2, 0
            regra_ref = f"vinculado_feeder_blc2: master {master_cda} (CDA {comp_cda or '?'})"
            vinculados_blc2.append({"veiculo": vid, "estrategia": est_blc2, "master": master_cda})
        veiculos_registrados.add(vid)
        gestor_por_veiculo[vid] = gc
        adicionados_cadastro += 1
        if eh_cancelado:
            cancelados_cadastro += 1
        linhas_veiculos.append((
            vid, est_id, slug, so_digitos(f_rec.get("CNPJ_Fundo")) or None, cn, "", nome,
            mandato, BENCHMARK_PADRAO[mandato], papel, master_cda, eh_ref, regra_ref,
            situacao, inicio_cad, cancelado_em, None, None, emendas_anteriores.get(vid), "cadastro",
        ))

    # 2) Fundos no cadastro legado `cad_fi.csv` (onde ficam os cancelados históricos)
    for cn, leg in legado_por_cnpj.items():
        vid = veiculo_id(cn, "")
        if vid in veiculos_registrados:
            continue
        gc = so_digitos(leg.get("CPF_CNPJ_GESTOR"))
        slug = cnpj_gestor_para_slug.get(gc)
        if not slug:
            continue
        nome = (leg.get("DENOM_SOCIAL") or "").strip()
        mandato = _inferir_mandato_cadastro(leg.get("CLASSE", ""), leg.get("CLASSE_ANBIMA", ""), nome)
        if mandato is None:
            continue
        eh_cotas = (leg.get("FUNDO_COTAS") or "").strip().upper() == "S"
        eh_master = "MASTER" in sem_acento(nome)
        papel = "feeder" if eh_cotas else ("master" if eh_master else "independente")
        est_blc2_leg, master_leg = _estrategia_por_blc2(cn, papel, slug)
        situacao = (leg.get("SIT") or "").strip()
        cancelado_em = (leg.get("DT_CANCEL") or "").strip() or None
        inicio_cad = legado_inicio_por_cnpj.get(cn) or (leg.get("DT_INI_ATIV") or leg.get("DT_CONST") or "").strip() or None
        eh_cancelado = bool(cancelado_em) or "CANCEL" in sem_acento(situacao)
        aberto_surv = (
            eh_cancelado
            and master_leg not in masters_conhecidos
            and _eh_aberto_sobrevivencia(nome, leg.get("FUNDO_EXCLUSIVO", ""), leg.get("PUBLICO_ALVO", ""), papel)
        )
        est_id = f"{slug}/encerrado-{cn}" if aberto_surv else f"{slug}/cadastro-{cn}"
        eh_ref = 1 if aberto_surv else 0
        regra_ref = "cadastro: estrategia encerrada (sobrevivencia)" if aberto_surv else None
        if est_blc2_leg:
            est_id, eh_ref = est_blc2_leg, 0
            regra_ref = f"vinculado_feeder_blc2: master {master_leg} (CDA {comp_cda or '?'})"
            vinculados_blc2.append({"veiculo": vid, "estrategia": est_blc2_leg, "master": master_leg})
        veiculos_registrados.add(vid)
        gestor_por_veiculo[vid] = gc
        adicionados_cadastro += 1
        if eh_cancelado:
            cancelados_cadastro += 1
        linhas_veiculos.append((
            vid, est_id, slug, cn, cn, "", nome,
            mandato, BENCHMARK_PADRAO[mandato], papel, master_leg, eh_ref, regra_ref,
            situacao, inicio_cad, cancelado_em, None, None, emendas_anteriores.get(vid), "cadastro",
        ))

    # Compatibilidade com banco legado aberto sem `banco.preparar(c)` (tabela aditiva da issue #161)
    c.execute(
        "CREATE TABLE IF NOT EXISTS veiculos_gestores (veiculo TEXT PRIMARY KEY, cnpj_gestor TEXT NOT NULL)"
    )

    with c:
        c.execute("DELETE FROM veiculos")
        c.executemany(
            "INSERT INTO veiculos (id, estrategia, gestora, cnpj_fundo, cnpj_classe, id_subclasse, nome, "
            "mandato, benchmark, papel, master, referencia, regra_referencia, situacao, inicio_cadastro, "
            "cancelado_em, antecessora, antecessora_fonte, emenda_em, origem) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            linhas_veiculos,
        )
        c.execute("DELETE FROM veiculos_gestores")
        c.executemany(
            "INSERT INTO veiculos_gestores (veiculo, cnpj_gestor) VALUES (?, ?)",
            sorted(gestor_por_veiculo.items()),
        )
        c.execute("DELETE FROM eventos_equipe")
        c.executemany(
            "INSERT INTO eventos_equipe (gestora, data, precisao, evento, url, fonte_tipo, confirmado) "
            "VALUES (?,?,?,?,?,?,?)",
            [
                (e.gestora, e.data, e.precisao, e.evento, e.url, e.fonte_tipo, 1 if e.confirmado else 0)
                for e in reg.eventos_equipe
            ],
        )

    # Banco já com cotas (reexecução do cadastro): reaplica a vinculação por série diária (issue #161).
    # Num banco novo as cotas ainda não existem; `atualizar_cotas` faz a vinculação ao final.
    vinculados_serie: list[dict] = []
    if c.execute("SELECT 1 FROM cotas LIMIT 1").fetchone():
        vinculados_serie = vincular_feeders_encerrados(c, caminho_veiculos=caminho_veiculos)

    n_referencias = c.execute("SELECT COUNT(*) FROM veiculos WHERE referencia = 1").fetchone()[0]

    return {
        "veiculos_json": sum(1 for x in linhas_veiculos if x[-1] == "veiculos.json"),
        "veiculos_cadastro": adicionados_cadastro,
        "cancelados_cadastro": cancelados_cadastro,
        "total_veiculos": len(linhas_veiculos),
        "referencias": n_referencias,
        "eventos_equipe": len(reg.eventos_equipe),
        "cda_blc2_competencia": comp_cda or None,
        "divergencias_blc2": divergencias_blc2,
        "feeders_vinculados_blc2": vinculados_blc2,
        "feeders_encerrados_vinculados": vinculados_serie,
    }


def ler_inf_diario_zip(
    conteudo_zip: bytes | Path,
    veiculos_alvo: set[str],
    meses_filtro: set[str] | None = None,
) -> tuple[list[tuple[str, str, float, float | None, int | None]], dict[str, str], int]:
    """Lê cotas diárias de um ZIP INF_DIARIO (mensal ou anual HIST) nos dois layouts (pré e pós-RCVM 175).

    Preserva rigorosamente a identidade `veiculo = "<cnpj14>:<id_subclasse>"`:
      - Layout legado (`CNPJ_FUNDO`, sem `ID_SUBCLASSE`) -> `id_subclasse = ""`
      - Layout RCVM 175 (`CNPJ_FUNDO_CLASSE`, `ID_SUBCLASSE`) -> usa o valor exato de `ID_SUBCLASSE`

    Retorna `(linhas, primeiras_datas_rcvm175_por_veiculo, total_linhas_csv)`.
    """
    zf = zipfile.ZipFile(conteudo_zip if isinstance(conteudo_zip, Path) else io.BytesIO(conteudo_zip))
    membros = [n for n in sorted(zf.namelist()) if n.lower().endswith(".csv")]
    if meses_filtro is not None:
        m6 = {m.replace("-", "") for m in meses_filtro}
        filtrados = [n for n in membros if any(k in n for k in m6)]
        if filtrados:
            membros = filtrados

    linhas: list[tuple[str, str, float, float | None, int | None]] = []
    emendas_175: dict[str, str] = {}
    total_csv = 0

    # Extrair conjunto de CNPJs alvo para pular rapidamente linhas irrelevantes antes de montar string
    cnpjs_alvo = {v.split(":", 1)[0] for v in veiculos_alvo}

    for membro in membros:
        with zf.open(membro) as f:
            reader = csv.reader(io.TextIOWrapper(f, encoding="latin-1", newline=""), delimiter=";")
            try:
                cab = next(reader)
            except StopIteration:
                continue
            idx = {nome.strip(): i for i, nome in enumerate(cab)}
            eh_175 = "CNPJ_FUNDO_CLASSE" in idx
            i_cnpj = idx.get("CNPJ_FUNDO_CLASSE") if eh_175 else idx.get("CNPJ_FUNDO")
            i_sub = idx.get("ID_SUBCLASSE")
            i_dia = idx.get("DT_COMPTC")
            i_cota = idx.get("VL_QUOTA")
            i_pl = idx.get("VL_PATRIM_LIQ")
            i_cot = idx.get("NR_COTST")
            if i_cnpj is None or i_dia is None or i_cota is None:
                continue

            for row in reader:
                total_csv += 1
                n_cols = len(row)
                if i_cnpj >= n_cols or i_dia >= n_cols or i_cota >= n_cols:
                    continue
                cn = so_digitos(row[i_cnpj])
                if cn not in cnpjs_alvo:
                    continue
                sub = row[i_sub].strip() if (i_sub is not None and i_sub < n_cols) else ""
                vid = f"{cn}:{sub}"
                if vid not in veiculos_alvo:
                    continue
                dia = row[i_dia].strip()
                if not dia:
                    continue
                if meses_filtro is not None and dia[:7] not in meses_filtro:
                    continue
                cota = _num_opt(row[i_cota])
                if cota is None or cota <= 0:
                    continue
                pl = _num_opt(row[i_pl]) if (i_pl is not None and i_pl < n_cols) else None
                cotistas = _int_opt(row[i_cot]) if (i_cot is not None and i_cot < n_cols) else None
                linhas.append((vid, dia, cota, pl, cotistas))
                if eh_175:
                    ant = emendas_175.get(vid)
                    if ant is None or dia < ant:
                        emendas_175[vid] = dia

    return linhas, emendas_175, total_csv


def _recalcular_referencias_com_cotistas(c: sqlite3.Connection, caminho_veiculos: Path | None = None) -> None:
    """Atualiza `referencia` e `regra_referencia` para estratégias de `veiculos.json` usando mediana de cotistas."""
    reg = carregar_modelo(caminho_veiculos)
    for est in reg.estrategias:
        rows = c.execute(
            "SELECT id, papel, nome, inicio_cadastro, origem FROM veiculos WHERE estrategia = ? AND origem = 'veiculos.json'",
            (est.id,),
        ).fetchall()
        if not rows:
            continue
        by_id = {v.id: v for v in est.veiculos}
        cands = []
        for r in rows:
            v = by_id.get(r["id"])
            if v is None:
                continue
            cands.append({
                "id": r["id"],
                "papel": r["papel"],
                "referencia": v.referencia,
                "referencia_motivo": v.referencia_motivo,
                "restrito": v.restrito,
                "publico_alvo": v.publico_alvo,
                "nome": r["nome"],
                "inicio_cadastro": r["inicio_cadastro"],
                "mediana_cotistas_12m": _mediana_cotistas_12m(c, r["id"]),
            })
        ref_id, regra = escolher_referencia(cands)
        c.execute("UPDATE veiculos SET referencia = 0, regra_referencia = NULL WHERE estrategia = ? AND origem = 'veiculos.json'", (est.id,))
        if ref_id:
            c.execute("UPDATE veiculos SET referencia = 1, regra_referencia = ? WHERE id = ?", (regra, ref_id))
    c.commit()


def atualizar_cotas(
    c: sqlite3.Connection,
    cli: httpx.Client | None,
    *,
    desde: str,
    ate: str,
    lote_meses: int = 12,
    pausa_s: float = PAUSA_PADRAO_S,
    forcar: bool = False,
    somente_ativos_ou_todos: str = "todos",
    caminho_veiculos: Path | None = None,
) -> dict:
    """Baixa e ingere cotas diárias INF_DIARIO (HIST anual <= 2020 e mensal >= 2021) em lotes (ADR 004 §4.8).

    Processa do mais novo para o mais velho. ZIP republicado com sha256 novo reprocessa o mês
    e preserva o hash anterior na tabela `arquivos`.
    """
    todos_meses = list(reversed(_meses_entre(desde, ate)))
    veiculos_rows = c.execute("SELECT id, antecessora, antecessora_fonte, origem, cancelado_em FROM veiculos").fetchall()
    veiculos_alvo: set[str] = set()
    for r in veiculos_rows:
        if somente_ativos_ou_todos == "veiculos.json" and r["origem"] != "veiculos.json":
            continue
        veiculos_alvo.add(r["id"])
        if r["antecessora"] and r["antecessora_fonte"]:
            veiculos_alvo.add(r["antecessora"])

    if not veiculos_alvo:
        return {"status": "vazio", "motivo": "sem veículos cadastrados; rode atualizar_cadastro primeiro"}

    # Competências já ingeridas no banco (mais recente prevalece por competência)
    ja_lidos = {
        r["competencia"]: r["sha256"]
        for r in c.execute("SELECT competencia, sha256 FROM arquivos WHERE competencia LIKE 'inf:%' ORDER BY baixado_em ASC")
    }

    # Agrupar tarefas de download: anos <= 2020 viram 1 ZIP anual (HIST); >= 2021 viram ZIPs mensais
    unidades: list[tuple[str, str, str, list[str]]] = []  # (chave_comp, url, nome_zip, meses_cobertos)
    anos_hist_vistos: set[int] = set()
    for ym in todos_meses:
        ano = int(ym[:4])
        if ano <= 2020:
            if ano in anos_hist_vistos:
                continue
            anos_hist_vistos.add(ano)
            meses_do_ano = [m for m in todos_meses if m.startswith(f"{ano:04d}-")]
            chave = f"inf:{ano:04d}"
            unidades.append((chave, INF_HIST_URL.format(ano=ano), f"inf_diario_fi_{ano:04d}.zip", meses_do_ano))
        else:
            ym6 = ym.replace("-", "")
            chave = f"inf:{ym}"
            unidades.append((chave, INF_MENSAL_URL.format(ym=ym6), f"inf_diario_fi_{ym6}.zip", [ym]))

    pendentes = unidades if forcar else [u for u in unidades if u[0] not in ja_lidos]
    if not pendentes:
        return {"status": "vazio", "meses_processados": 0, "cotas_gravadas": 0, "arquivos_novos": 0}

    selecionadas: list[tuple[str, str, str, list[str]]] = []
    meses_acum = 0
    for u in pendentes:
        selecionadas.append(u)
        meses_acum += len(u[3])
        if lote_meses > 0 and meses_acum >= lote_meses:
            break

    cotas_gravadas = 0
    arquivos_novos = 0
    meses_ok: list[str] = []
    ausentes: list[str] = []
    emendas_global: dict[str, str] = {}

    for chave, url, nome_zip, meses_cobertos in selecionadas:
        p_zip = baixar_cvm(cli, url, nome_zip, pausa_s=pausa_s, forcar=forcar)
        if p_zip is None or not p_zip.exists():
            ausentes.extend(meses_cobertos)
            continue
        sha = _sha256_arquivo(p_zip)
        if not forcar and ja_lidos.get(chave) == sha:
            continue

        linhas, emendas_175, total_csv = ler_inf_diario_zip(p_zip, veiculos_alvo, set(meses_cobertos))
        eh_novo = registrar_arquivo(c, sha, url, chave, p_zip.stat().st_size, total_csv)
        if eh_novo:
            arquivos_novos += 1

        if linhas:
            c.executemany(
                "INSERT OR REPLACE INTO cotas (veiculo, dia, cota, pl, cotistas, arquivo) VALUES (?,?,?,?,?,?)",
                [(v, d, q, pl, cot, sha) for v, d, q, pl, cot in linhas],
            )
            cotas_gravadas += len(linhas)

        for vid, d175 in emendas_175.items():
            ant = emendas_global.get(vid)
            if ant is None or d175 < ant:
                emendas_global[vid] = d175

        c.commit()
        meses_ok.extend(meses_cobertos)
        log.info("INF_DIARIO %s: %d cotas (%d linhas CSV, sha %s)", chave, len(linhas), total_csv, sha[:10])

    # Atualiza emenda_em somente para veículos que têm cotas tanto antes quanto a partir do layout RCVM 175
    if emendas_global:
        for vid, d175 in emendas_global.items():
            r_min = c.execute("SELECT MIN(dia) AS dmin FROM cotas WHERE veiculo = ?", (vid,)).fetchone()
            if r_min and r_min["dmin"] and r_min["dmin"] < d175:
                r_atual = c.execute("SELECT emenda_em FROM veiculos WHERE id = ?", (vid,)).fetchone()
                atual = r_atual["emenda_em"] if r_atual else None
                if atual is None or d175 < atual:
                    c.execute("UPDATE veiculos SET emenda_em = ? WHERE id = ?", (d175, vid))
        c.commit()

    _recalcular_referencias_com_cotistas(c, caminho_veiculos)
    vinculados = vincular_feeders_encerrados(c, caminho_veiculos=caminho_veiculos)

    return {
        "status": "ok" if meses_ok else "vazio",
        "meses_processados": len(meses_ok),
        "meses": sorted(meses_ok),
        "ausentes": sorted(ausentes),
        "cotas_gravadas": cotas_gravadas,
        "arquivos_novos": arquivos_novos,
        "pendentes_restantes": max(0, len(pendentes) - len(selecionadas)),
        "feeders_encerrados_vinculados": len(vinculados),
    }


def vincular_feeders_encerrados(
    c: sqlite3.Connection,
    parametros: dict | None = None,
    caminho_veiculos: Path | None = None,
) -> list[dict]:
    """Liga feeders encerrados do cadastro à estratégia viva que replicavam (ADR 004 §4.2, issue #161).

    Para cada `<slug>/encerrado-<cnpj>` (`origem='cadastro'`, `referencia=1`), procura veículos vivos de
    `veiculos.json` da mesma gestora e mesmo CNPJ de gestor com série diária praticamente idêntica
    (`series.PARAMETROS_DEDUP_FEEDER`). O par aprovado vira `estrategia=<viva>`, `referencia=0` e
    `regra_referencia='vinculado_feeder_encerrado: ...'`; a linha e as cotas ficam (só o agrupamento muda).
    Com `caminho_veiculos`, só estratégias declaradas naquele arquivo podem receber o vínculo.
    """
    permitidas: set[str] | None = None
    if caminho_veiculos is not None:
        permitidas = {e.id for e in carregar_modelo(caminho_veiculos).estrategias}
    vinculos = D.detectar_feeders_encerrados(c, parametros, estrategias_permitidas=permitidas)
    if vinculos:
        with c:
            c.executemany(
                "UPDATE veiculos SET estrategia = ?, referencia = 0, regra_referencia = ? "
                "WHERE id = ? AND origem = 'cadastro'",
                [(v["estrategia"], D.regra_referencia(v), v["veiculo"]) for v in vinculos],
            )
        for v in vinculos:
            log.info("feeder encerrado %s vinculado a %s (%s)", v["veiculo"], v["estrategia"], v["veiculo_vivo"])
    return vinculos
