"""Configuração de modelos de fronteira por papel para agentes de teses de gestoras (ADR 004 §5.4).

Respeita a chave única `INVESTIR_LLM` (padrão `nenhum` → modo 100% determinístico) e permite configurar
cada papel via `INVESTIR_LLM_GESTORAS_{LEITOR,CONTRADITORIO,VERIFICADOR,ANALISTA}` no formato `executor[:modelo]`.
O teto diário e o registro de chamadas seguem `terminal.modelos.chamar` em `terminal.sqlite`.
"""

from __future__ import annotations

import functools
import os
import shutil
from dataclasses import dataclass

from ...pesquisa import debate
from ...terminal import modelos as tmod

# Modelos de fronteira padrão por CLI de assinatura (ADR 004 §5.4; pesquisa/debate.py).
MODELOS_FRONTEIRA: dict[str, str] = {
    "claude": "claude-opus-5-5",
    "codex": os.environ.get("INVESTIR_CODEX_MODEL") or "gpt-6.2-sol",
}

CHAMADAS_RODADA_PADRAO = 12
_DESLIGADOS = frozenset({"", "nenhum", "none", "0", "fake", "deterministico"})


@dataclass(frozen=True)
class PapelModelo:
    papel: str
    executor_nome: str
    modelo: str
    executor: tmod.Executor | None
    independencia: str  # 'deterministico' | 'fornecedor_distinto' | 'mesma_familia'


def chamadas_por_rodada() -> int:
    bruto = (os.environ.get("INVESTIR_LLM_GESTORAS_CHAMADAS_RODADA") or "").strip()
    if not bruto:
        return CHAMADAS_RODADA_PADRAO
    try:
        v = int(bruto)
    except ValueError as exc:
        raise ValueError(f"INVESTIR_LLM_GESTORAS_CHAMADAS_RODADA inválido: {bruto!r}") from exc
    if v < 0:
        raise ValueError(f"INVESTIR_LLM_GESTORAS_CHAMADAS_RODADA deve ser >= 0: {bruto!r}")
    return v


def _parse_spec(spec: str) -> tuple[str, str | None]:
    bruto = (spec or "").strip()
    if not bruto:
        return "nenhum", None
    if ":" in bruto:
        exe, mod = bruto.split(":", 1)
        return exe.strip().lower(), mod.strip() or None
    return bruto.lower(), None


def _outro_executor(nome: str) -> str | None:
    candidatos = [k for k in debate.EXECUTORES if k != nome]
    for c in candidatos:
        if shutil.which(c):
            return c
    return None


def _construir_executor(nome: str, modelo: str | None) -> tuple[tmod.Executor, str]:
    if nome not in debate.EXECUTORES:
        raise ValueError(f"executor de LLM inválido: {nome!r} (use nenhum, claude ou codex)")
    modelo_efetivo = modelo or MODELOS_FRONTEIRA.get(nome) or "padrao"
    fn = functools.partial(debate.EXECUTORES[nome], modelo=modelo_efetivo)
    return fn, modelo_efetivo


def configurar_papeis(
    exes: dict[str, tmod.Executor | None] | None = None,
) -> dict[str, PapelModelo]:
    """Resolve executor, modelo de fronteira e grau de independência para cada papel da frente de teses.

    Se `exes` for injetado (ex.: testes com executores falsos), não consulta variáveis de ambiente nem CLIs.
    """
    if exes is not None:
        out: dict[str, PapelModelo] = {}
        leitor_fn = exes.get("leitor")
        for papel in ("leitor", "analista", "contraditorio", "verificador"):
            fn = exes.get(papel)
            if fn is None:
                out[papel] = PapelModelo(papel, "nenhum", "nenhum", None, "deterministico")
                continue
            nome = getattr(fn, "executor_nome", None) or getattr(fn, "__name__", None) or "injetado"
            mod = getattr(fn, "modelo_nome", None) or "injetado"
            if papel in ("contraditorio", "verificador"):
                indep = getattr(fn, "independencia", None)
                if not indep:
                    if leitor_fn is not None and fn is leitor_fn:
                        indep = "mesma_familia"
                    else:
                        indep = "fornecedor_distinto"
            else:
                indep = "padrao"
            out[papel] = PapelModelo(papel, str(nome), str(mod), fn, indep)
        return out

    base = tmod.executor_nome()
    if base in _DESLIGADOS:
        # Chave única INVESTIR_LLM desligada -> tudo determinístico (ADR 004 §5.4)
        return {
            p: PapelModelo(p, "nenhum", "nenhum", None, "deterministico")
            for p in ("leitor", "analista", "contraditorio", "verificador")
        }

    # 1. Leitor
    l_env = os.environ.get("INVESTIR_LLM_GESTORAS_LEITOR") or ""
    l_exe, l_mod = _parse_spec(l_env) if l_env.strip() else (base, None)
    if l_exe in _DESLIGADOS:
        leitor_cfg = PapelModelo("leitor", "nenhum", "nenhum", None, "deterministico")
    else:
        fn, mod_ef = _construir_executor(l_exe, l_mod)
        leitor_cfg = PapelModelo("leitor", l_exe, mod_ef, fn, "padrao")

    # 2. Analista (opcional; padrão determinístico salvo se explicitamente configurado)
    a_env = os.environ.get("INVESTIR_LLM_GESTORAS_ANALISTA") or ""
    a_exe, a_mod = _parse_spec(a_env) if a_env.strip() else ("nenhum", None)
    if a_exe in _DESLIGADOS:
        analista_cfg = PapelModelo("analista", "nenhum", "nenhum", None, "deterministico")
    else:
        fn, mod_ef = _construir_executor(a_exe, a_mod)
        analista_cfg = PapelModelo("analista", a_exe, mod_ef, fn, "independente_cego")

    # 3. Contraditório: outro fornecedor quando a CLI existir; senão mesmo executor com 'mesma_familia'
    c_env = os.environ.get("INVESTIR_LLM_GESTORAS_CONTRADITORIO") or ""
    if c_env.strip():
        c_exe, c_mod = _parse_spec(c_env)
        if c_exe in _DESLIGADOS:
            contra_cfg = PapelModelo("contraditorio", "nenhum", "nenhum", None, "deterministico")
        else:
            fn, mod_ef = _construir_executor(c_exe, c_mod)
            indep = "fornecedor_distinto" if c_exe != leitor_cfg.executor_nome else "mesma_familia"
            contra_cfg = PapelModelo("contraditorio", c_exe, mod_ef, fn, indep)
    else:
        ref_exe = leitor_cfg.executor_nome if leitor_cfg.executor_nome != "nenhum" else base
        outro = _outro_executor(ref_exe)
        if outro is not None:
            fn, mod_ef = _construir_executor(outro, None)
            contra_cfg = PapelModelo("contraditorio", outro, mod_ef, fn, "fornecedor_distinto")
        else:
            fn, mod_ef = _construir_executor(ref_exe, None)
            contra_cfg = PapelModelo("contraditorio", ref_exe, mod_ef, fn, "mesma_familia")

    # 4. Verificador (2ª checagem opcional): padrão = mesmo do contraditório
    v_env = os.environ.get("INVESTIR_LLM_GESTORAS_VERIFICADOR") or ""
    if v_env.strip():
        v_exe, v_mod = _parse_spec(v_env)
        if v_exe in _DESLIGADOS:
            verif_cfg = PapelModelo("verificador", "nenhum", "nenhum", None, "deterministico")
        else:
            fn, mod_ef = _construir_executor(v_exe, v_mod)
            indep = "fornecedor_distinto" if v_exe != leitor_cfg.executor_nome else "mesma_familia"
            verif_cfg = PapelModelo("verificador", v_exe, mod_ef, fn, indep)
    else:
        verif_cfg = PapelModelo(
            "verificador",
            contra_cfg.executor_nome,
            contra_cfg.modelo,
            contra_cfg.executor,
            contra_cfg.independencia,
        )

    return {
        "leitor": leitor_cfg,
        "analista": analista_cfg,
        "contraditorio": contra_cfg,
        "verificador": verif_cfg,
    }
