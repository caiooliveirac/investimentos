"""Orquestrador dos 5 agentes de tese sobre documentos coletados pela t4 (ADR 004 §5.3 e §5.11).

Fluxo por documento:
  1. triagem       (sem modelo) → menções, páginas, entidades
  2. leitor        (fronteira)  → propostas cruas com trechos literais
  3. validador     (Python)     → portões 1–8 (trecho literal, página, números, injeção, marketing, mecanismo)
  4. analista      (cego)       → pesquisa.fatos point-in-time (data_documento e hoje), valuation
  5. contraditório (mecânico + fronteira outro fornecedor) → argumentos + juiz mecânico
  6. verificador   (Python + 2ª checagem opcional) → evidencias, gt_teses_versoes | gt_rejeicoes, lacunas, catalisadores

Em modo determinístico (`INVESTIR_LLM=nenhum` / sem executor de leitor), nenhuma tese atribuída é criada:
ficam apenas menções com trecho literal e página, análise independente numérica e lacunas. Sem cota de teses.
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from typing import Any

from ...mercado import base as mbase
from ...radar import base as rbase
from ...terminal import banco as tbanco, modelos as tmod
from ...teses import evidencia as tevid
from ...teses.evidencia import Dados
from ..catalisadores import banco as gc
from ..fontes import ingestao as fingestao, registro as freg
from . import analista, banco, contraditorio, entidades, leitor, modelos as gmod, triagem, verificador


def _fonte_permite_leitura(doc: dict[str, Any], reg: freg.Registro | None) -> bool:
    if doc.get("classe") not in ("primaria", "entrevista"):
        return False
    if str(doc.get("fonte") or "").endswith("/manual"):
        return True
    if reg is None:
        return True
    for f in reg.todas_fontes():
        if f.id == doc.get("fonte"):
            return bool(f.estado == "ativa" and f.llm and f.permissao.estado == "verificada"
                        and not freg.exclui_url(f, doc["url"]))
    return False


def _persistir_leitura_completa(
    c: sqlite3.Connection,
    *,
    doc: dict[str, Any],
    sha: str,
    modo: str,
    leitor_rotulo: str,
    resultado: str,
    resumo: dict[str, Any],
    etapas: list[dict[str, Any]],
    mencoes_triagem: list[dict[str, Any]],
    itens_propostas: list[dict[str, Any]],
    rejeicoes_diretas: list[dict[str, Any]],
    cp: sqlite3.Connection | None = None,
) -> tuple[int, list[dict[str, Any]], list[dict[str, Any]]]:
    """Grava `gt_leituras` e todas as tabelas filhas sem qualquer UPDATE (100% só acréscimo)."""
    with tbanco.gravar(c):
        leitura_id = banco.registrar_leitura(
            c,
            documento=doc["id"],
            artefato_sha256=sha,
            gestora=doc["gestora"],
            modo=modo,
            prompt_versao=leitor.PROMPT_VERSAO,
            leitor=leitor_rotulo,
            resultado=resultado,
            resumo=resumo,
        )
        for et in etapas:
            banco.registrar_etapa(
                c,
                leitura=leitura_id,
                etapa=et["etapa"],
                inicio=et["inicio"],
                fim=et.get("fim"),
                entradas_sha=et["entradas_sha"],
                saida_sha=et.get("saida_sha"),
                erro=et.get("erro"),
                chamada=et.get("chamada"),
            )
        for m in mencoes_triagem:
            banco.registrar_mencao(
                c,
                leitura=leitura_id,
                gestora=doc["gestora"],
                documento=doc["id"],
                artefato_sha256=sha,
                empresa=m["empresa"],
                nome_citado=m["nome_citado"],
                resolucao=m["resolucao"],
                pagina=m["pagina"],
                inicio=m["inicio"],
                trecho=m["trecho"],
                evidencia=m["evidencia"],
            )
        rejs_gravadas: list[dict[str, Any]] = []
        for rj in rejeicoes_diretas:
            rid = banco.registrar_rejeicao(
                c,
                leitura=leitura_id,
                gestora=doc["gestora"],
                documento=doc["id"],
                empresa=rj.get("empresa"),
                nome_citado=rj.get("nome_citado"),
                motivo=rj["motivo"],
                detalhe=rj.get("detalhe") or "",
            )
            rejs_gravadas.append({"id": rid, **rj})

        teses_gravadas: list[dict[str, Any]] = []
        for item in itens_propostas:
            pid = banco.registrar_proposta(
                c,
                leitura=leitura_id,
                conteudo=item["conteudo"],
                hash_conteudo_val=item["hash"],
                chamada=item.get("chamada"),
            )
            if item.get("rejeicao_pre") is not None:
                rj = item["rejeicao_pre"]
                rid = banco.registrar_rejeicao(
                    c,
                    leitura=leitura_id,
                    gestora=doc["gestora"],
                    documento=doc["id"],
                    empresa=rj.get("empresa"),
                    nome_citado=rj.get("nome_citado"),
                    motivo=rj["motivo"],
                    detalhe=rj.get("detalhe") or "",
                )
                rejs_gravadas.append({"id": rid, "proposta": pid, **rj})
                continue
            parecer_id: int | None = None
            if item.get("parecer") is not None:
                pr = item["parecer"]
                parecer_id = banco.registrar_parecer(
                    c,
                    proposta=pid,
                    modo=pr["modo"],
                    autor=pr["autor"],
                    independencia=pr["independencia"],
                    conteudo=pr["conteudo"],
                    veredito=pr["veredito"],
                )
            if item.get("avaliacao") is not None:
                res_v = verificador.persistir_avaliacao(
                    c,
                    leitura=leitura_id,
                    doc=doc,
                    avaliacao=item["avaliacao"],
                    parecer_id=parecer_id,
                    cp=cp,
                )
                if res_v["classificacao"] in ("tese_completa", "tese_parcial"):
                    teses_gravadas.append(res_v | {"proposta": pid, "parecer": parecer_id})
                else:
                    rejs_gravadas.append(res_v | {"proposta": pid})

        return leitura_id, teses_gravadas, rejs_gravadas


def ler_documento(
    c: sqlite3.Connection,
    doc_id: str,
    *,
    conta: tmod.Conta,
    exes: dict[str, tmod.Executor | None] | None = None,
    cp: sqlite3.Connection | None = None,
    cm: sqlite3.Connection | None = None,
    cr: sqlite3.Connection | None = None,
    cf: sqlite3.Connection | None = None,
    hoje: date | None = None,
    reg: freg.Registro | None = None,
) -> dict[str, Any]:
    """Executa o pipeline completo de 6 etapas para um documento de `fontes.sqlite` (ADR 004 §5.3 e §5.11)."""
    banco.preparar(c)
    gc.preparar(c)
    hoje_ef = hoje or date.today()
    papeis = gmod.configurar_papeis(exes)
    modo = "llm" if papeis["leitor"].executor is not None else "deterministico"
    leitor_rotulo = (
        f"{papeis['leitor'].executor_nome}:{papeis['leitor'].modelo}"
        if modo == "llm"
        else "nenhum"
    )

    fechar_cf = False
    if cf is None:
        cf = fingestao.abrir()
        fechar_cf = True
    fechar_cp = False
    if cp is None:
        cp = tbanco.abrir_leitura(tbanco._home_leitura() / "pesquisa" / "pesquisa.sqlite")
        fechar_cp = cp is not None
    fechar_cm = False
    if cm is None:
        cm = mbase.abrir_leitura()
        fechar_cm = cm is not None
    fechar_cr = False
    if cr is None:
        p_radar = rbase.caminho()
        if p_radar.is_file():
            cr = tevid._ro(p_radar)
            fechar_cr = cr is not None

    escopo_anterior = conta.documento
    try:
        doc = fingestao.documento(cf, doc_id)
        if doc is None:
            raise KeyError(f"documento não encontrado em fontes.sqlite: {doc_id}")
        versao = doc.get("versao") or {}
        conta.documento = (doc_id, doc["gestora"], doc["fonte"])
        sha = versao.get("sha256") or ""
        reg_ativo = reg if reg is not None else freg.carregar()

        # Idempotência pelo hash do artefato + modo + versão de prompt + leitor (ADR 004 §5.3)
        if sha:
            ant = banco.leitura_anterior(
                c,
                documento=doc_id,
                artefato_sha256=sha,
                modo=modo,
                prompt_versao=leitor.PROMPT_VERSAO,
                leitor=leitor_rotulo,
            )
            if ant is not None:
                return {
                    "leitura": ant["id"],
                    "documento": doc_id,
                    "resultado": ant["resultado"],
                    "modo": modo,
                    "idempotente": True,
                    "resumo": ant["resumo"],
                }

        etapas: list[dict[str, Any]] = []
        rejeicoes_diretas: list[dict[str, Any]] = []

        # Validação de elegibilidade do documento (notícia ou sem data -> rejeição registrada)
        if doc.get("classe") not in ("primaria", "entrevista") or not _fonte_permite_leitura(doc, reg_ativo):
            rejeicoes_diretas.append(
                {
                    "motivo": "fonte_noticia",
                    "detalhe": f"documento de classe '{doc.get('classe')}' ou fonte com llm=false não entra na leitura",
                }
            )
            lid, _, rejs = _persistir_leitura_completa(
                c,
                doc=doc,
                sha=sha or "0" * 64,
                modo=modo,
                leitor_rotulo=leitor_rotulo,
                resultado="sem_tese",
                resumo={"rejeicoes": len(rejeicoes_diretas), "motivo": "fonte_noticia"},
                etapas=etapas,
                mencoes_triagem=[],
                itens_propostas=[],
                rejeicoes_diretas=rejeicoes_diretas,
                cp=cp,
            )
            return {"leitura": lid, "documento": doc_id, "resultado": "sem_tese", "modo": modo, "teses": [], "rejeicoes": rejs}

        data_ref_str = versao.get("data_referencia") or doc.get("data_referencia")
        data_origem = versao.get("data_origem") or doc.get("data_origem") or "desconhecida"
        if not data_ref_str or data_origem == "desconhecida":
            rejeicoes_diretas.append({"motivo": "sem_data", "detalhe": "documento sem data de origem conhecida"})
            lid, _, rejs = _persistir_leitura_completa(
                c,
                doc=doc,
                sha=sha or "0" * 64,
                modo=modo,
                leitor_rotulo=leitor_rotulo,
                resultado="sem_tese",
                resumo={"rejeicoes": len(rejeicoes_diretas), "motivo": "sem_data"},
                etapas=etapas,
                mencoes_triagem=[],
                itens_propostas=[],
                rejeicoes_diretas=rejeicoes_diretas,
                cp=cp,
            )
            return {"leitura": lid, "documento": doc_id, "resultado": "sem_tese", "modo": modo, "teses": [], "rejeicoes": rejs}

        texto = tevid.texto_do_artefato(sha) if sha else None
        if not texto or not texto.strip():
            lid, _, _ = _persistir_leitura_completa(
                c,
                doc=doc,
                sha=sha or "0" * 64,
                modo=modo,
                leitor_rotulo=leitor_rotulo,
                resultado="adiada",
                resumo={"motivo": "artefato ausente ou sem texto"},
                etapas=etapas,
                mencoes_triagem=[],
                itens_propostas=[],
                rejeicoes_diretas=[],
                cp=cp,
            )
            return {"leitura": lid, "documento": doc_id, "resultado": "adiada", "modo": modo, "teses": [], "rejeicoes": []}

        data_doc = date.fromisoformat(str(data_ref_str)[:10])
        dic = entidades.dicionario(cp=cp, cm=cm, ct=c)

        # ---------------- Etapa 1: Triagem determinística (sempre roda)
        t_ini = tbanco.agora()
        res_tri = triagem.triar(c, leitura=None, doc=doc, dic=dic, texto=texto, cp=cp)
        etapas.append(
            {
                "etapa": "triagem",
                "inicio": t_ini,
                "fim": tbanco.agora(),
                "entradas_sha": tmod.sha(sha),
                "saida_sha": tmod.sha(json.dumps([m["id"] for m in res_tri["mencoes"]])),
                "erro": None,
                "chamada": None,
            }
        )

        if not res_tri["mencoes"] and modo == "deterministico":
            lid, _, _ = _persistir_leitura_completa(
                c,
                doc=doc,
                sha=sha,
                modo=modo,
                leitor_rotulo=leitor_rotulo,
                resultado="sem_empresa",
                resumo={"mencoes": 0, "empresas": 0},
                etapas=etapas,
                mencoes_triagem=[],
                itens_propostas=[],
                rejeicoes_diretas=[],
                cp=cp,
            )
            return {
                "leitura": lid,
                "documento": doc_id,
                "resultado": "sem_empresa",
                "modo": modo,
                "mencoes": [],
                "teses": [],
                "rejeicoes": [],
            }

        # Se triagem achou 0 empresas mesmo em modo LLM, encerra como 'sem_empresa' sem gastar modelo (ADR 004 §5.3)
        if not res_tri["mencoes"]:
            lid, _, _ = _persistir_leitura_completa(
                c,
                doc=doc,
                sha=sha,
                modo=modo,
                leitor_rotulo=leitor_rotulo,
                resultado="sem_empresa",
                resumo={"mencoes": 0, "empresas": 0},
                etapas=etapas,
                mencoes_triagem=[],
                itens_propostas=[],
                rejeicoes_diretas=[],
                cp=cp,
            )
            if versao.get("retencao") == "efemera":
                fingestao.expurgar(cf, lidos={doc_id})
            return {
                "leitura": lid,
                "documento": doc_id,
                "resultado": "sem_empresa",
                "modo": modo,
                "mencoes": [],
                "teses": [],
                "rejeicoes": [],
            }

        dados_oficina = Dados(hoje=hoje_ef)
        try:
            # ---------------- Modo determinístico (sem leitor): roda analista independente numérico e encerra com menções
            if modo == "deterministico":
                analises_det: dict[str, Any] = {}
                t_an_ini = tbanco.agora()
                for emp_grp in res_tri["empresas"]:
                    ent = emp_grp["entidade"]
                    analises_det[ent.id] = analista.analisar(
                        c,
                        entidade=ent,
                        data_documento=data_doc,
                        hoje=hoje_ef,
                        sujeito=f"no:{ent.id}",
                        cp=cp,
                        dados=dados_oficina,
                    )
                etapas.append(
                    {
                        "etapa": "analista",
                        "inicio": t_an_ini,
                        "fim": tbanco.agora(),
                        "entradas_sha": tmod.sha(",".join(sorted(analises_det))),
                        "saida_sha": tmod.sha(json.dumps({k: v["afirmacoes_ids"] for k, v in analises_det.items()}, sort_keys=True)),
                        "erro": None,
                        "chamada": None,
                    }
                )
                lid, _, _ = _persistir_leitura_completa(
                    c,
                    doc=doc,
                    sha=sha,
                    modo=modo,
                    leitor_rotulo="nenhum",
                    resultado="mencoes",
                    resumo={
                        "mencoes": len(res_tri["mencoes"]),
                        "empresas": len(res_tri["empresas"]),
                        "teses": 0,
                        "nota": "modo determinístico: nenhuma tese atribuída sem leitor",
                    },
                    etapas=etapas,
                    mencoes_triagem=res_tri["mencoes"],
                    itens_propostas=[],
                    rejeicoes_diretas=[],
                    cp=cp,
                )
                return {
                    "leitura": lid,
                    "documento": doc_id,
                    "resultado": "mencoes",
                    "modo": modo,
                    "mencoes": res_tri["mencoes"],
                    "empresas": [e["entidade"].id for e in res_tri["empresas"]],
                    "analises": analises_det,
                    "teses": [],
                    "rejeicoes": [],
                }

            # ---------------- Etapa 2: Leitor de tese (LLM de fronteira)
            t_leit_ini = tbanco.agora()
            try:
                res_leitor = leitor.ler(
                    c,
                    leitura=None,
                    doc=doc,
                    texto=texto,
                    empresas_triagem=res_tri["empresas"],
                    conta=conta,
                    exe=papeis["leitor"].executor,
                )
            except tmod.OrcamentoEsgotado as exc:
                etapas.append(
                    {
                        "etapa": "leitor",
                        "inicio": t_leit_ini,
                        "fim": tbanco.agora(),
                        "entradas_sha": tmod.sha(sha),
                        "saida_sha": None,
                        "erro": str(exc)[:400],
                        "chamada": None,
                    }
                )
                lid, _, _ = _persistir_leitura_completa(
                    c,
                    doc=doc,
                    sha=sha,
                    modo=modo,
                    leitor_rotulo=leitor_rotulo,
                    resultado="teto",
                    resumo={"erro": str(exc)[:300]},
                    etapas=etapas,
                    mencoes_triagem=res_tri["mencoes"],
                    itens_propostas=[],
                    rejeicoes_diretas=[],
                    cp=cp,
                )
                return {
                    "leitura": lid,
                    "documento": doc_id,
                    "resultado": "teto",
                    "modo": modo,
                    "erro": str(exc),
                    "teses": [],
                    "rejeicoes": [],
                }

            erros_exec_leitor = res_leitor.get("erros_execucao") or []
            chamadas_ok_leitor = int(res_leitor.get("chamadas_validas") or 0)
            etapas.append(
                {
                    "etapa": "leitor",
                    "inicio": t_leit_ini,
                    "fim": tbanco.agora(),
                    "entradas_sha": tmod.sha(sha),
                    "saida_sha": tmod.sha(json.dumps([p["hash"] for p in res_leitor["propostas"]])) if chamadas_ok_leitor else None,
                    "erro": erros_exec_leitor[0]["motivo"][:400] if erros_exec_leitor and not chamadas_ok_leitor else None,
                    "chamada": res_leitor["chamadas"][-1] if res_leitor["chamadas"] else None,
                }
            )
            # Se todos os blocos falharam por erro de execução do modelo, registra 'erro' (não queima doc nem expurga efêmera!)
            if erros_exec_leitor and chamadas_ok_leitor == 0 and not res_leitor["propostas"]:
                err_msg = "; ".join(e["motivo"] for e in erros_exec_leitor)[:300]
                lid, _, _ = _persistir_leitura_completa(
                    c,
                    doc=doc,
                    sha=sha,
                    modo=modo,
                    leitor_rotulo=leitor_rotulo,
                    resultado="erro",
                    resumo={"erro": err_msg, "blocos_com_erro": len(erros_exec_leitor)},
                    etapas=etapas,
                    mencoes_triagem=res_tri["mencoes"],
                    itens_propostas=[],
                    rejeicoes_diretas=[],
                    cp=cp,
                )
                return {
                    "leitura": lid,
                    "documento": doc_id,
                    "resultado": "erro",
                    "modo": modo,
                    "erro": err_msg,
                    "teses": [],
                    "rejeicoes": [],
                }
            for rej_esq in res_leitor["rejeicoes_esquema"]:
                rejeicoes_diretas.append({"motivo": "esquema_invalido", "detalhe": rej_esq["motivo"]})

            # ---------------- Etapas 3, 4, 5 e 6 por proposta
            itens_propostas: list[dict[str, Any]] = []
            cache_analise: dict[str, dict[str, Any]] = {}
            teto_atingido: str | None = None

            for p_entry in res_leitor["propostas"]:
                prop = p_entry["proposta"]

                # Etapa 3: Validador (portões 1–8)
                t_val_ini = tbanco.agora()
                pre = verificador.pre_validar(c, doc=doc, texto=texto, proposta=prop, dic=dic, fonte_permitida=True)
                etapas.append(
                    {
                        "etapa": "validador",
                        "inicio": t_val_ini,
                        "fim": tbanco.agora(),
                        "entradas_sha": p_entry["hash"],
                        "saida_sha": tmod.sha(json.dumps({"ok": pre["ok"], "motivo": pre.get("motivo")})),
                        "erro": None,
                        "chamada": None,
                    }
                )
                if not pre["ok"]:
                    itens_propostas.append(
                        p_entry
                        | {
                            "rejeicao_pre": {
                                "empresa": pre.get("empresa"),
                                "nome_citado": prop.nome_citado,
                                "motivo": pre["motivo"],
                                "detalhe": pre.get("detalhe") or "",
                                "classificacao": pre["classificacao"],
                            }
                        }
                    )
                    continue

                ent = pre["entidade"]
                tid_prev = banco.tese_id(doc["gestora"], ent.id, prop.lado)

                # Etapa 4: Analista independente (cego para o texto da gestora)
                t_an_ini = tbanco.agora()
                try:
                    if ent.id not in cache_analise:
                        cache_analise[ent.id] = analista.analisar(
                            c,
                            entidade=ent,
                            data_documento=data_doc,
                            hoje=hoje_ef,
                            sujeito=f"gt:{tid_prev}",
                            cp=cp,
                            dados=dados_oficina,
                            conta=conta,
                            exe=papeis["analista"].executor,
                        )
                    an = cache_analise[ent.id]
                    etapas.append(
                        {
                            "etapa": "analista",
                            "inicio": t_an_ini,
                            "fim": tbanco.agora(),
                            "entradas_sha": tmod.sha(f"{ent.id}|{data_doc.isoformat()}|{hoje_ef.isoformat()}"),
                            "saida_sha": tmod.sha(json.dumps(an["afirmacoes_ids"])),
                            "erro": None,
                            "chamada": an.get("chamada"),
                        }
                    )
                except tmod.OrcamentoEsgotado as exc:
                    teto_atingido = str(exc)
                    etapas.append(
                        {
                            "etapa": "analista",
                            "inicio": t_an_ini,
                            "fim": tbanco.agora(),
                            "entradas_sha": tmod.sha(ent.id),
                            "saida_sha": None,
                            "erro": teto_atingido[:400],
                            "chamada": None,
                        }
                    )
                    break

                # Etapa 5: Contraditório (mecânico + LLM opcional de outro fornecedor)
                t_ct_ini = tbanco.agora()
                try:
                    par = contraditorio.avaliar(
                        c,
                        proposta_id=None,
                        gestora=doc["gestora"],
                        empresa_id=ent.id,
                        ticker=ent.tickers[0] if ent.tickers else prop.ticker,
                        data_documento=data_doc,
                        hoje=hoje_ef,
                        itens=pre["itens"],
                        catalisadores=pre["catalisadores"],
                        falsificadores_medidos=prop.falsificadores_medidos,
                        analise=an,
                        cr=cr,
                        conta=conta,
                        exe=papeis["contraditorio"].executor,
                        independencia=papeis["contraditorio"].independencia,
                        reg=reg_ativo,
                    )
                    etapas.append(
                        {
                            "etapa": "contraditorio",
                            "inicio": t_ct_ini,
                            "fim": tbanco.agora(),
                            "entradas_sha": p_entry["hash"],
                            "saida_sha": tmod.sha(json.dumps({"veredito": par["veredito"], "descartados": par["descartados"]})),
                            "erro": None,
                            "chamada": par.get("chamada"),
                        }
                    )
                except tmod.OrcamentoEsgotado as exc:
                    teto_atingido = str(exc)
                    etapas.append(
                        {
                            "etapa": "contraditorio",
                            "inicio": t_ct_ini,
                            "fim": tbanco.agora(),
                            "entradas_sha": p_entry["hash"],
                            "saida_sha": None,
                            "erro": teto_atingido[:400],
                            "chamada": None,
                        }
                    )
                    break

                # Etapa 6: Verificador (evidências, Portão 9, CDA, Portão 10)
                t_vf_ini = tbanco.agora()
                try:
                    av = verificador.avaliar_final(
                        c,
                        doc=doc,
                        proposta=prop,
                        pre=pre,
                        analise=an,
                        parecer=par,
                        cp=cp,
                        cr=cr,
                        conta=conta,
                        exe_verificador=papeis["verificador"].executor,
                        reg=reg_ativo,
                    )
                    etapas.append(
                        {
                            "etapa": "verificador",
                            "inicio": t_vf_ini,
                            "fim": tbanco.agora(),
                            "entradas_sha": p_entry["hash"],
                            "saida_sha": tmod.sha(json.dumps({"classificacao": av["classificacao"], "tese": av.get("tese")})),
                            "erro": None,
                            "chamada": av.get("chamada"),
                        }
                    )
                except tmod.OrcamentoEsgotado as exc:
                    teto_atingido = str(exc)
                    etapas.append(
                        {
                            "etapa": "verificador",
                            "inicio": t_vf_ini,
                            "fim": tbanco.agora(),
                            "entradas_sha": p_entry["hash"],
                            "saida_sha": None,
                            "erro": teto_atingido[:400],
                            "chamada": None,
                        }
                    )
                    break

                itens_propostas.append(p_entry | {"parecer": par, "avaliacao": av})

            if teto_atingido is not None:
                # Não persiste versões parciais ao interromper por teto, preservando reprocessamento limpo na próxima janela
                lid, teses_g, rejs_g = _persistir_leitura_completa(
                    c,
                    doc=doc,
                    sha=sha,
                    modo=modo,
                    leitor_rotulo=leitor_rotulo,
                    resultado="teto",
                    resumo={"erro": teto_atingido[:300], "propostas_interrompidas": len(res_leitor["propostas"])},
                    etapas=etapas,
                    mencoes_triagem=res_tri["mencoes"],
                    itens_propostas=[],
                    rejeicoes_diretas=[],
                    cp=cp,
                )
                return {
                    "leitura": lid,
                    "documento": doc_id,
                    "resultado": "teto",
                    "modo": modo,
                    "erro": teto_atingido,
                    "teses": teses_g,
                    "rejeicoes": rejs_g,
                }

            n_teses_prev = sum(
                1
                for it in itens_propostas
                if it.get("avaliacao") and it["avaliacao"]["classificacao"] in ("tese_completa", "tese_parcial")
            )
            if n_teses_prev > 0:
                res_final = "teses"
            elif res_tri["mencoes"] and not itens_propostas and not rejeicoes_diretas:
                res_final = "sem_tese"
            elif res_tri["mencoes"] and any(
                (it.get("rejeicao_pre") or {}).get("classificacao") == "mencao"
                or (it.get("avaliacao") or {}).get("classificacao") == "mencao"
                for it in itens_propostas
            ):
                res_final = "mencoes"
            else:
                res_final = "sem_tese"

            resumo = {
                "mencoes": len(res_tri["mencoes"]),
                "empresas": len(res_tri["empresas"]),
                "propostas": len(itens_propostas),
                "teses": n_teses_prev,
                "rejeicoes": len(rejeicoes_diretas)
                + sum(
                    1
                    for it in itens_propostas
                    if it.get("rejeicao_pre") is not None
                    or (it.get("avaliacao") and it["avaliacao"]["classificacao"] not in ("tese_completa", "tese_parcial"))
                ),
            }
            lid, teses_g, rejs_g = _persistir_leitura_completa(
                c,
                doc=doc,
                sha=sha,
                modo=modo,
                leitor_rotulo=leitor_rotulo,
                resultado=res_final,
                resumo=resumo,
                etapas=etapas,
                mencoes_triagem=res_tri["mencoes"],
                itens_propostas=itens_propostas,
                rejeicoes_diretas=rejeicoes_diretas,
                cp=cp,
            )

            # Retenção efêmera: expurga bruto/texto após leitura concluída (ADR 004 §5.3)
            if versao.get("retencao") == "efemera":
                fingestao.expurgar(cf, lidos={doc_id})

            return {
                "leitura": lid,
                "documento": doc_id,
                "resultado": res_final,
                "modo": modo,
                "mencoes": res_tri["mencoes"],
                "teses": teses_g,
                "rejeicoes": rejs_g,
                "resumo": resumo,
            }
        finally:
            for conn in (dados_oficina.mercado, dados_oficina.pesquisa, dados_oficina.radar):
                if conn is not None:
                    conn.close()
    finally:
        conta.documento = escopo_anterior
        if fechar_cf and cf is not None:
            cf.close()
        if fechar_cp and cp is not None:
            cp.close()
        if fechar_cm and cm is not None:
            cm.close()
        if fechar_cr and cr is not None:
            cr.close()


def trabalhar(
    *,
    limite: int = 3,
    por_gestora: int = 1,
    max_segundos: float = 900,
    exes: dict[str, tmod.Executor | None] | None = None,
    hoje: date | None = None,
    c: sqlite3.Connection | None = None,
    cf: sqlite3.Connection | None = None,
    cp: sqlite3.Connection | None = None,
    cm: sqlite3.Connection | None = None,
    cr: sqlite3.Connection | None = None,
    reg: freg.Registro | None = None,
) -> dict[str, Any]:
    """Consome a fila em rodízio (`fontes.ingestao.pendentes_de_leitura`) e roda os agentes (ADR 004 §5.11)."""
    fechar_c = c is None
    fechar_cf = cf is None
    c = c or tbanco.conectar()
    cf = cf or fingestao.abrir()
    banco.preparar(c)

    papeis = gmod.configurar_papeis(exes)
    modo = "llm" if papeis["leitor"].executor is not None else "deterministico"
    conta = tmod.Conta(max_chamadas=gmod.chamadas_por_rodada(), max_segundos=max_segundos)
    t_ini = time.monotonic()

    try:
        rotulo = f"{papeis['leitor'].executor_nome}:{papeis['leitor'].modelo}" if modo == "llm" else "nenhum"
        agora = datetime.now(UTC)
        concluidas = "('sem_empresa','sem_tese','mencoes','teses')"
        lidos = set(map(tuple, c.execute(
            f"""SELECT DISTINCT documento, artefato_sha256 FROM gt_leituras
                WHERE modo=? AND prompt_versao=? AND leitor=?
                AND (resultado IN {concluidas} OR (resultado IN ('erro','adiada') AND ts >= ?))""",
            (modo, leitor.PROMPT_VERSAO, rotulo, (agora - timedelta(hours=1)).isoformat()),
        )))
        por_casa = dict(c.execute(
            """SELECT gestora, COUNT(*) FROM gt_leituras WHERE modo=? AND ts >= ? GROUP BY gestora""",
            (modo, (agora - timedelta(days=1)).isoformat()),
        ))
        pendentes = fingestao.pendentes_de_leitura(
            cf, limite=limite, por_gestora=por_gestora, versoes_lidas=lidos,
            leituras_por_casa=por_casa, reg=reg,
        )
        resultados: list[dict[str, Any]] = []
        teto_atingido = False

        for p in pendentes:
            if (time.monotonic() - t_ini) >= max_segundos:
                break
            res = ler_documento(
                c,
                p["id"],
                conta=conta,
                exes=exes,
                cp=cp,
                cm=cm,
                cr=cr,
                cf=cf,
                hoje=hoje,
                reg=reg,
            )
            resultados.append(res)
            if res.get("resultado") == "teto":
                teto_atingido = True
                break

        return {
            "modo": modo,
            "pendentes_avaliados": len(pendentes),
            "lidos": len(resultados),
            "teses": sum(len(r.get("teses") or []) for r in resultados),
            "rejeicoes": sum(len(r.get("rejeicoes") or []) for r in resultados),
            "sem_empresa": sum(1 for r in resultados if r.get("resultado") == "sem_empresa"),
            "sem_tese": sum(1 for r in resultados if r.get("resultado") == "sem_tese"),
            "mencoes_docs": sum(1 for r in resultados if r.get("resultado") == "mencoes"),
            "teto_atingido": teto_atingido,
            "custo": {
                "chamadas": conta.chamadas,
                "tokens": conta.tokens,
                "custo_lista_usd": round(conta.custo_lista_usd, 6),
                "modelos": sorted(set(conta.modelos)),
            },
            "documentos": resultados,
        }
    finally:
        if fechar_cf:
            cf.close()
        if fechar_c:
            c.close()
