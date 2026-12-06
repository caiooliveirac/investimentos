"""Carga, sobreposição controlada (`radar.json:gestoras_fontes`) e hash do registro de fontes (ADR 004 §2.3)."""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from importlib.resources import files
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from pydantic import ValidationError

from ...radar.base import sem_acento
from .banco import _home_leitura
from .modelo import ORDEM_PERMISSAO, ORDEM_RETENCAO, Fonte, Gestora, Registro

CHAVES_AJUSTE = frozenset({"limites", "frequencia_dias", "backfill_desde", "parametros", "estado"})
CHAVES_PARAMETROS_BLOQUEADAS_AJUSTE = frozenset({
    "token_env",
    "endpoint",
    "headers",
    "graphql_url",
    "api_url",
    "metodo",
    "corpo_json",
    "base_url",
})


def exclui_url(fonte: Fonte, url: str) -> bool:
    """Aplica o filtro editorial também ao acervo já indexado (incluindo URLs percent-encoded/acentuadas)."""
    padrao = fonte.parametros.get("excluir_url")
    if not padrao:
        return False
    dec = unquote(url)
    return bool(re.search(padrao, url, re.I) or re.search(padrao, dec, re.I) or re.search(padrao, sem_acento(dec), re.I))


def _caminho_overlay(overlay: Path | None = None) -> Path:
    return overlay if overlay is not None else _home_leitura() / "radar.json"


def _ler_fragmentos_catalogo(raiz_pkg: Any) -> list[Any]:
    """Lê fragmentos modulares em `catalogo/*.json` em ordem alfabética."""
    extras: list[Any] = []
    cat = raiz_pkg / "catalogo"
    if not cat.is_dir():
        return extras
    arqs = sorted(
        (p for p in cat.iterdir() if p.is_file() and p.name.endswith(".json")),
        key=lambda p: p.name,
    )
    for arq in arqs:
        bruto = json.loads(arq.read_text(encoding="utf-8"))
        if isinstance(bruto, list):
            extras.extend(bruto)
        elif isinstance(bruto, dict):
            if "schema_version" in bruto and bruto["schema_version"] != "gestoras-1":
                raise ValueError(f"{arq.name}: schema_version inválido: {bruto['schema_version']!r}")
            gestoras_frag = bruto.get("gestoras")
            if not isinstance(gestoras_frag, list):
                raise ValueError(f"{arq.name}: esperado campo 'gestoras' como lista")
            extras.extend(gestoras_frag)
        else:
            raise ValueError(f"{arq.name}: formato de fragmento inválido")
    return extras


def carregar_versionado() -> Registro:
    """Carrega o registro versionado do pacote mesclando eventuais `catalogo/*.json`. Lança ValidationError se inválido."""
    raiz = files("investir.gestoras.fontes")
    dados = json.loads((raiz / "registro.json").read_text(encoding="utf-8"))
    if isinstance(dados, dict):
        gestoras = list(dados.get("gestoras") or [])
        gestoras.extend(_ler_fragmentos_catalogo(raiz))
        dados["gestoras"] = gestoras
    return Registro.model_validate(dados)


def _relaxa_politica(base: Fonte, nova: Fonte) -> list[str]:
    erros: list[str] = []
    if nova.permissao.autorizacao is not None:
        return erros
    if ORDEM_RETENCAO[nova.retencao] > ORDEM_RETENCAO[base.retencao]:
        erros.append(
            f"fonte {nova.id}: overlay relaxa retencao ({base.retencao} -> {nova.retencao}) sem permissao.autorizacao"
        )
    if nova.llm and not base.llm:
        erros.append(f"fonte {nova.id}: overlay ativa llm=true sem permissao.autorizacao")
    if ORDEM_PERMISSAO[nova.permissao.estado] > ORDEM_PERMISSAO[base.permissao.estado]:
        erros.append(
            f"fonte {nova.id}: overlay relaxa permissao.estado "
            f"({base.permissao.estado} -> {nova.permissao.estado}) sem permissao.autorizacao"
        )
    return erros


def _aplicar_overlay(base: Registro, secao: Any) -> tuple[Registro, list[str]]:
    if secao is None:
        return base, []
    if not isinstance(secao, dict):
        return base, ["gestoras_fontes deve ser um objeto JSON"]

    erros: list[str] = []
    permitidas = {"desativar", "ajustes", "fontes", "gestoras"}
    extras = sorted(set(secao) - permitidas)
    if extras:
        erros.append(f"gestoras_fontes contém chaves não suportadas: {extras}")

    dados = json.loads(base.model_dump_json())
    por_slug: dict[str, dict[str, Any]] = {g["slug"]: g for g in dados["gestoras"]}
    base_fontes: dict[str, Fonte] = {f.id: f for f in base.todas_fontes()}

    def _localizar_fonte(fid: str) -> tuple[dict[str, Any], int] | None:
        for g in dados["gestoras"]:
            for idx, f in enumerate(g["fontes"]):
                if f["id"] == fid:
                    return g, idx
        return None

    # 1. gestoras completas novas ou substituídas
    novas_gestoras = secao.get("gestoras")
    if novas_gestoras is not None:
        if not isinstance(novas_gestoras, list):
            erros.append("gestoras_fontes.gestoras deve ser uma lista")
        else:
            for item in novas_gestoras:
                try:
                    g_val = Gestora.model_validate(item)
                except ValidationError as exc:
                    erros.append(f"gestora inválida no overlay: {exc.errors()[0]['msg']}")
                    continue
                for f_nova in g_val.fontes:
                    if f_nova.id in base_fontes:
                        erros.extend(_relaxa_politica(base_fontes[f_nova.id], f_nova))
                d_g = json.loads(g_val.model_dump_json())
                if g_val.slug in por_slug:
                    idx = next(i for i, x in enumerate(dados["gestoras"]) if x["slug"] == g_val.slug)
                    dados["gestoras"][idx] = d_g
                    por_slug[g_val.slug] = d_g
                else:
                    dados["gestoras"].append(d_g)
                    por_slug[g_val.slug] = d_g

    # 2. fontes completas novas ou substituídas por id
    novas_fontes = secao.get("fontes")
    if novas_fontes is not None:
        if not isinstance(novas_fontes, list):
            erros.append("gestoras_fontes.fontes deve ser uma lista")
        else:
            for item in novas_fontes:
                try:
                    f_val = Fonte.model_validate(item)
                except ValidationError as exc:
                    erros.append(f"fonte inválida no overlay: {exc.errors()[0]['msg']}")
                    continue
                if f_val.id in base_fontes:
                    erros.extend(_relaxa_politica(base_fontes[f_val.id], f_val))
                alvo_g = por_slug.get(f_val.gestora)
                if alvo_g is None:
                    erros.append(f"fonte {f_val.id}: gestora {f_val.gestora!r} não existe no registro")
                    continue
                d_f = json.loads(f_val.model_dump_json())
                loc = _localizar_fonte(f_val.id)
                if loc is not None:
                    loc[0]["fontes"][loc[1]] = d_f
                else:
                    alvo_g["fontes"].append(d_f)
                    alvo_g["sem_arquivo"] = None

    # 3. ajustes pontuais por id (nunca altera permissao, retencao nem llm)
    ajustes = secao.get("ajustes")
    if ajustes is not None:
        if not isinstance(ajustes, dict):
            erros.append("gestoras_fontes.ajustes deve ser um objeto")
        else:
            for fid, patch in ajustes.items():
                if not isinstance(patch, dict):
                    erros.append(f"ajuste de {fid}: esperado objeto")
                    continue
                proibidas = sorted(set(patch) - CHAVES_AJUSTE)
                if proibidas:
                    erros.append(f"ajuste de {fid}: campos proibidos em ajustes: {proibidas}")
                    continue
                if "estado" in patch and patch["estado"] != "pausada":
                    erros.append(f"ajuste de {fid}: 'estado' em ajustes só aceita 'pausada'")
                    continue
                loc = _localizar_fonte(fid)
                if loc is None:
                    erros.append(f"ajuste de {fid}: fonte não encontrada")
                    continue
                f_dict = deepcopy(loc[0]["fontes"][loc[1]])
                for k, v in patch.items():
                    if k == "limites" and isinstance(v, dict):
                        f_dict["limites"] = {**f_dict.get("limites", {}), **v}
                    elif k == "parametros" and isinstance(v, dict):
                        proib_p = sorted(set(v) & CHAVES_PARAMETROS_BLOQUEADAS_AJUSTE)
                        if proib_p:
                            erros.append(f"ajuste de {fid}: chaves proibidas em parametros: {proib_p}")
                            break
                        f_dict["parametros"] = {**f_dict.get("parametros", {}), **v}
                    else:
                        f_dict[k] = v
                else:
                    try:
                        Fonte.model_validate(f_dict)
                    except ValidationError as exc:
                        erros.append(f"ajuste de {fid}: {exc.errors()[0]['msg']}")
                        continue
                    loc[0]["fontes"][loc[1]] = f_dict

    # 4. desativar por id (sempre aceito para ids existentes)
    desativar = secao.get("desativar")
    if desativar is not None:
        if not isinstance(desativar, list) or not all(isinstance(x, str) for x in desativar):
            erros.append("gestoras_fontes.desativar deve ser uma lista de ids")
        else:
            for fid in desativar:
                loc = _localizar_fonte(fid)
                if loc is None:
                    erros.append(f"desativar {fid}: fonte não encontrada")
                else:
                    loc[0]["fontes"][loc[1]]["estado"] = "pausada"

    if erros:
        return base, erros
    try:
        return Registro.model_validate(dados), []
    except ValidationError as exc:
        return base, [f"registro pós-overlay inválido: {exc.errors()[0]['msg']}"]


def _ler_overlay(overlay: Path | None = None) -> tuple[Any, list[str]]:
    caminho = _caminho_overlay(overlay)
    if not caminho.exists():
        return None, []
    try:
        bruto = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, [f"overlay ilegível ({caminho.name}): {exc}"]
    if not isinstance(bruto, dict):
        return None, [f"overlay ({caminho.name}) deve ser um objeto JSON"]
    return bruto.get("gestoras_fontes"), []


def erros_do_overlay(overlay: Path | None = None) -> list[str]:
    """Lista erros de validação da seção `gestoras_fontes` do overlay; vazio se ausente ou válido."""
    secao, erros = _ler_overlay(overlay)
    if erros or secao is None:
        return erros
    _, erros_reg = _aplicar_overlay(carregar_versionado(), secao)
    return erros_reg


def carregar(overlay: Path | None = None) -> Registro:
    """Carrega o registro versionado com overlay; nunca lança por overlay inválido (cai no versionado)."""
    base = carregar_versionado()
    secao, erros = _ler_overlay(overlay)
    if erros or secao is None:
        return base
    reg, _ = _aplicar_overlay(base, secao)
    return reg


def fontes_ativas(reg: Registro) -> list[Fonte]:
    """Apenas fontes ativas com permissão verificada."""
    return [f for f in reg.todas_fontes() if f.estado == "ativa" and f.permissao.estado == "verificada"]


def sha_do_registro(reg: Registro) -> str:
    """SHA-256 do JSON canônico do registro (registrado em cada rodada)."""
    canonico = json.dumps(reg.model_dump(mode="json"), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonico.encode("utf-8")).hexdigest()
