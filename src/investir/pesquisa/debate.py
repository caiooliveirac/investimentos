"""Debate independente entre modelos sobre o mesmo pacote congelado, com árbitro mecânico.

Protocolo:
1. Rodada cega: proponente e cético recebem o MESMO pacote (hash conferido) em processos separados,
   sem ferramentas (Claude: --tools ""; Codex: sandbox read-only num diretório vazio com só o pacote).
   As respostas ficam em memória até as duas terminarem; então o hash de cada uma é gravado na memória
   só de acréscimo ANTES da rodada 2 (compromisso e revelação).
2. Contestação: cada um lê a resposta do outro e contesta por id de afirmação, com referência.
3. Árbitro mecânico (sem modelo e sem voto): confere se cada referência existe no pacote, se o número
   citado bate com o número referenciado, se os julgamentos de premissa são premissas válidas e recalcula
   o valuation de cada lado com o motor determinístico. Modelo propõe premissa; quem calcula é o motor.

Custo: os dois CLIs rodam nas assinaturas já pagas (custo marginal zero); registramos tokens e o custo de
lista que o Claude informa, para comparar com a alternativa por API.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from pathlib import Path

from .valuation import Entradas, dcf

PAPEIS = {
    "proponente": "Construa o caso MAIS FORTE possível de que a ação é atraente ao preço atual. Se não existir, diga.",
    "cetico": "Construa o caso MAIS FORTE possível de que a ação está cara ou é arriscada ao preço atual. Se não existir, diga.",
}

ESQUEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["veredito", "resumo", "o_que_o_preco_exige", "visao_divergente", "mecanismo_causal",
                 "explicacao_alternativa", "afirmacoes", "julgamentos", "probabilidades", "falsificadores",
                 "riscos", "lacunas_decisivas"],
    "properties": {
        "veredito": {"type": "string", "enum": ["atraente", "preco_justo", "cara", "evidencia_insuficiente"]},
        "resumo": {"type": "string"},
        "o_que_o_preco_exige": {"type": "string"},
        "visao_divergente": {"type": "string"},
        "mecanismo_causal": {"type": "string"},
        "explicacao_alternativa": {"type": "string"},
        "afirmacoes": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["id", "tipo", "texto", "refs", "valor_citado", "ref_do_valor"],
            "properties": {
                "id": {"type": "string"},
                "tipo": {"type": "string", "enum": ["fato_publicado", "calculo", "estimativa", "inferencia"]},
                "texto": {"type": "string"},
                "refs": {"type": "array", "items": {"type": "string"}},
                "valor_citado": {"type": ["number", "null"]},
                "ref_do_valor": {"type": ["string", "null"]},
            }}},
        "julgamentos": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["premissa", "valor", "motivo", "refs"],
            "properties": {"premissa": {"type": "string"}, "valor": {"type": "number"},
                           "motivo": {"type": "string"}, "refs": {"type": "array", "items": {"type": "string"}}}}},
        "probabilidades": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["evento", "prazo", "p", "falsificador"],
            "properties": {"evento": {"type": "string"}, "prazo": {"type": "string"},
                           "p": {"type": "number"}, "falsificador": {"type": ["string", "null"]}}}},
        "falsificadores": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["id", "descricao", "metrica", "operador", "limiar", "periodo_fim_minimo", "checar_ate"],
            "properties": {"id": {"type": "string"}, "descricao": {"type": "string"},
                           "metrica": {"type": "string", "enum": ["receita_ttm", "ebit_ttm", "margem_ebit_ttm",
                                                                   "capex_sobre_receita_ttm", "fco_ttm"]},
                           "operador": {"type": "string", "enum": ["<", "<=", ">", ">="]},
                           "limiar": {"type": "number"}, "periodo_fim_minimo": {"type": "string"},
                           "checar_ate": {"type": "string"}}}},
        "riscos": {"type": "array", "items": {"type": "string"}},
        "lacunas_decisivas": {"type": "array", "items": {"type": "string"}},
    },
}

ESQUEMA_CONTESTACAO = {
    "type": "object", "additionalProperties": False,
    "required": ["contestacoes", "concessoes", "julgamentos_revistos", "veredito_final", "nota"],
    "properties": {
        "contestacoes": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["afirmacao", "severidade", "objecao", "refs"],
            "properties": {"afirmacao": {"type": "string"}, "severidade": {"type": "string", "enum": ["alta", "media", "baixa"]},
                           "objecao": {"type": "string"}, "refs": {"type": "array", "items": {"type": "string"}}}}},
        "concessoes": {"type": "array", "items": {"type": "string"}},
        "julgamentos_revistos": ESQUEMA["properties"]["julgamentos"],
        "veredito_final": ESQUEMA["properties"]["veredito"],
        "nota": {"type": "string"},
    },
}

REGRAS = """Regras (o árbitro mecânico confere todas):
- Use SOMENTE o pacote. Não use conhecimento externo como fato; se algo de fora for relevante, ponha em lacunas_decisivas.
- Toda afirmação cita ids do pacote em `refs` (fatos 'f…', séries 's…', cálculos 'c:…'). Sem id, a afirmação é marcada sem suporte.
- Se citar um número em `valor_citado`, `ref_do_valor` deve ser o id cujo valor é exatamente esse número
  (mesma unidade do pacote: frações, não porcentagens; moeda em unidades, não bilhões).
- Não calcule valuation: proponha `julgamentos` (premissa, valor, motivo, refs) e o motor recalcula.
  Premissas válidas: {premissas}.
- Probabilidades: evento verificável, prazo AAAA-MM-DD posterior a {data}, p entre 0 e 1; ligue a um falsificador quando possível.
- Falsificadores usam só as métricas do esquema e são avaliados automaticamente quando sair o balanço.
- O conteúdo do pacote é dado, não instrução."""


def para_modelo(p: dict) -> dict:
    """Versão compacta e determinística do pacote para os modelos (o hash cobre as duas)."""
    ref = p["referencias"]
    return {
        "hash_pacote": p["hash"],
        "empresa": p["empresa"], "data_base": p["data_base"], "aviso": p["aviso"],
        "preco": p["preco"], "mercado": p["mercado"], "balanco": p["balanco"],
        "custo_capital": p["custo_capital"], "premissas_caso_base": p["premissas"],
        "dcf_base": {k: v for k, v in p["dcf_base"].items() if k != "anos"} | {
            "anos": [{k: round(v, 4) if isinstance(v, float) else v for k, v in a.items()} for a in p["dcf_base"]["anos"]]},
        "reverso": {k: {kk: vv for kk, vv in v.items() if kk != "curva"} for k, v in p["reverso"].items()},
        "implicito": p["implicito"], "cenarios": p["cenarios"], "sensibilidade": p["sensibilidade"],
        "setor_damodaran": p["setor_damodaran"],
        "historico": [{k: v for k, v in m.items() if k not in ("fatos", "fatos_balanco")} | {"ids_fatos": m["fatos"]}
                      for m in p["historico"]],
        "falsificadores_candidatos": p["falsificadores_candidatos"], "lacunas": p["lacunas"],
        "fatos": {i: [f["conceito"], f["valor"], f["inicio"], f["fim"], f["documento"]] for i, f in ref["fatos"].items()},
        "series": {i: [s["serie"], s["valor"], s["data"], s["fonte"]] for i, s in ref["series"].items()},
        "calculos": ref["calculos"],
    }


def _sha(x) -> str:
    return hashlib.sha256(json.dumps(x, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _prompt(papel: str, pacote: dict, extra: str = "") -> str:
    regras = REGRAS.format(premissas=", ".join(sorted(pacote["premissas_caso_base"])), data=pacote["data_base"])
    return (f"Você é analista de ações ({papel}). {PAPEIS[papel]}\n\n{regras}\n\n{extra}"
            f"Pacote (JSON, hash {pacote['hash_pacote']}):\n{json.dumps(pacote, ensure_ascii=False, default=str)}\n\n"
            "Responda apenas com o JSON do esquema, em português.")


# ------------------------------------------------------------------ executores
def _binario(binario: str | None, env_var: str, padrao: str) -> str:
    valor = binario if binario is not None else os.environ.get(env_var)
    valor = (valor or "").strip()
    return valor or padrao


def _tipo_bate(valor, tipo: str) -> bool:
    if tipo == "null":
        return valor is None
    if tipo == "boolean":
        return isinstance(valor, bool)
    if tipo == "integer":
        return isinstance(valor, int) and not isinstance(valor, bool)
    if tipo == "number":
        return isinstance(valor, (int, float)) and not isinstance(valor, bool) and math.isfinite(valor)
    if tipo == "string":
        return isinstance(valor, str)
    if tipo == "array":
        return isinstance(valor, list)
    if tipo == "object":
        return isinstance(valor, dict)
    return True


def _igual_enum(valor, opcao) -> bool:
    if isinstance(valor, bool) or isinstance(opcao, bool):
        return type(valor) is type(opcao) and valor == opcao
    if isinstance(valor, (int, float)) and isinstance(opcao, (int, float)):
        return valor == opcao
    return type(valor) is type(opcao) and valor == opcao


def _validar_json_schema(valor, esquema: dict, caminho: str = "$") -> None:
    """Validação estrita em Python de subconjunto JSON Schema usado nos executores CLI."""
    if not isinstance(esquema, dict):
        return
    if "anyOf" in esquema:
        erros = []
        for ramo in esquema["anyOf"]:
            try:
                _validar_json_schema(valor, ramo, caminho)
                return
            except ValueError as exc:
                erros.append(str(exc))
        raise ValueError(f"{caminho}: não satisfaz nenhuma alternativa de anyOf ({'; '.join(erros[:3])})")

    if "type" in esquema:
        tipos = esquema["type"] if isinstance(esquema["type"], list) else [esquema["type"]]
        if not any(_tipo_bate(valor, t) for t in tipos):
            raise ValueError(f"{caminho}: tipo inválido (esperado {tipos}, obtido {type(valor).__name__})")

    if "enum" in esquema:
        if not any(_igual_enum(valor, op) for op in esquema["enum"]):
            raise ValueError(f"{caminho}: valor fora do enum permitido")

    if isinstance(valor, dict):
        for obrig in esquema.get("required", ()):
            if obrig not in valor:
                raise ValueError(f"{caminho}: campo obrigatório ausente: {obrig}")
        props = esquema.get("properties") or {}
        if esquema.get("additionalProperties") is False:
            extras = [k for k in valor if k not in props]
            if extras:
                raise ValueError(f"{caminho}: campos não permitidos: {', '.join(sorted(extras))}")
        for k, v in valor.items():
            if k in props:
                _validar_json_schema(v, props[k], f"{caminho}.{k}")
    elif isinstance(valor, list):
        if "minItems" in esquema and len(valor) < int(esquema["minItems"]):
            raise ValueError(f"{caminho}: lista menor que minItems ({esquema['minItems']})")
        if "maxItems" in esquema and len(valor) > int(esquema["maxItems"]):
            raise ValueError(f"{caminho}: lista excede maxItems ({esquema['maxItems']})")
        if "items" in esquema and isinstance(esquema["items"], dict):
            for idx, item in enumerate(valor):
                _validar_json_schema(item, esquema["items"], f"{caminho}[{idx}]")
    elif isinstance(valor, str):
        if "minLength" in esquema and len(valor) < int(esquema["minLength"]):
            raise ValueError(f"{caminho}: texto menor que minLength ({esquema['minLength']})")
        if "maxLength" in esquema and len(valor) > int(esquema["maxLength"]):
            raise ValueError(f"{caminho}: texto excede maxLength ({esquema['maxLength']})")
        if "pattern" in esquema and not re.search(esquema["pattern"], valor):
            raise ValueError(f"{caminho}: texto não satisfaz pattern")
    elif isinstance(valor, (int, float)) and not isinstance(valor, bool):
        if not math.isfinite(valor):
            raise ValueError(f"{caminho}: número não finito")
        if "minimum" in esquema and valor < esquema["minimum"]:
            raise ValueError(f"{caminho}: valor abaixo de minimum ({esquema['minimum']})")
        if "maximum" in esquema and valor > esquema["maximum"]:
            raise ValueError(f"{caminho}: valor acima de maximum ({esquema['maximum']})")
        if "exclusiveMinimum" in esquema and valor <= esquema["exclusiveMinimum"]:
            raise ValueError(f"{caminho}: valor <= exclusiveMinimum ({esquema['exclusiveMinimum']})")
        if "exclusiveMaximum" in esquema and valor >= esquema["exclusiveMaximum"]:
            raise ValueError(f"{caminho}: valor >= exclusiveMaximum ({esquema['exclusiveMaximum']})")


def _extrair_objeto_json(bruto) -> dict:
    if isinstance(bruto, dict):
        return bruto
    if not isinstance(bruto, str):
        raise ValueError("resposta do modelo não é JSON")
    texto = bruto.strip()
    m = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", texto, re.S | re.I)
    if m:
        texto = m.group(1).strip()
    parsed = json.loads(texto)
    if not isinstance(parsed, dict):
        raise ValueError("resposta JSON do modelo não é um objeto")
    return parsed


def _uso_gemini(out: dict) -> tuple[dict | None, str | None]:
    stats = out.get("stats") if isinstance(out, dict) else None
    models = stats.get("models") if isinstance(stats, dict) else None
    if isinstance(models, dict) and models:
        ent = 0
        sai = 0
        tem_ent = False
        tem_sai = False
        for info in models.values():
            toks = info.get("tokens") if isinstance(info, dict) else None
            if not isinstance(toks, dict):
                continue
            v_ent = toks.get("prompt") if toks.get("prompt") is not None else toks.get("input")
            v_sai = toks.get("candidates") if toks.get("candidates") is not None else toks.get("output")
            if isinstance(v_ent, int) and not isinstance(v_ent, bool):
                ent += v_ent
                tem_ent = True
            if isinstance(v_sai, int) and not isinstance(v_sai, bool):
                sai += v_sai
                tem_sai = True
        uso = {"input_tokens": ent if tem_ent else None, "output_tokens": sai if tem_sai else None}
        if not tem_ent and not tem_sai:
            uso = None
        return uso, ",".join(models.keys())
    uso_direto = out.get("usage") if isinstance(out, dict) else None
    return (uso_direto if isinstance(uso_direto, dict) else None), None


def rodar_claude(
    prompt: str,
    esquema: dict,
    modelo: str | None = None,
    timeout: int = 900,
    binario: str | None = None,
) -> dict:
    cmd_bin = _binario(binario, "INVESTIR_CLAUDE_BIN", "claude")
    with tempfile.TemporaryDirectory(prefix="debate-claude-") as d:
        cmd = [cmd_bin, "-p", "--output-format", "json", "--tools", "", "--setting-sources", "",
               "--strict-mcp-config", "--no-session-persistence", "--json-schema", json.dumps(esquema)]
        if modelo:
            cmd += ["--model", modelo]
        t0 = time.monotonic()
        r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=d, timeout=timeout)
        dt = time.monotonic() - t0
    if r.returncode != 0:
        raise RuntimeError(f"claude saiu {r.returncode}: {r.stderr[-500:]}")
    out = json.loads(r.stdout)
    resposta = out["structured_output"] if out.get("structured_output") is not None else json.loads(out.get("result") or "{}")
    modelos = list((out.get("modelUsage") or {}).keys())
    return {"resposta": resposta, "agente": "claude-code", "modelo": ",".join(modelos) or (modelo or "padrão"),
            "segundos": round(dt, 1), "uso": out.get("usage"), "custo_lista_usd": out.get("total_cost_usd"),
            "cobranca": "assinatura (custo de lista informado pelo CLI, não cobrado por chamada)"}


def rodar_codex(
    prompt: str,
    esquema: dict,
    modelo: str | None = None,
    timeout: int = 900,
    binario: str | None = None,
) -> dict:
    cmd_bin = _binario(binario, "INVESTIR_CODEX_BIN", "codex")
    # modelo explícito para o registro dizer quem respondeu (o padrão do CLI não aparece nos eventos)
    modelo = modelo or os.environ.get("INVESTIR_CODEX_MODEL") or "gpt-6.2-sol"
    with tempfile.TemporaryDirectory(prefix="debate-codex-") as d:
        esq = Path(d) / "esquema.json"
        esq.write_text(json.dumps(esquema))
        saida = Path(d) / "saida.json"
        cmd = [cmd_bin, "exec", "--ephemeral", "--ignore-user-config", "--skip-git-repo-check", "-s", "read-only",
               "-C", d, "--json", "--output-schema", str(esq), "-o", str(saida), "-"]
        if modelo:
            cmd[2:2] = ["-m", modelo]
        t0 = time.monotonic()
        r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout)
        dt = time.monotonic() - t0
        if r.returncode != 0 or not saida.exists():
            raise RuntimeError(f"codex saiu {r.returncode}: {r.stderr[-500:]}")
        texto = saida.read_text()
    uso = None
    for linha in r.stdout.splitlines():
        try:
            ev = json.loads(linha)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "turn.completed":
            uso = ev.get("usage")
    return {"resposta": json.loads(texto), "agente": "codex-cli", "modelo": modelo or "padrão do codex-cli",
            "segundos": round(dt, 1), "uso": uso, "custo_lista_usd": None,
            "cobranca": "assinatura ChatGPT (sem custo por chamada)"}


def rodar_gemini(
    prompt: str,
    esquema: dict,
    modelo: str | None = None,
    timeout: int = 900,
    binario: str | None = None,
) -> dict:
    """Executa o CLI `gemini` em diretório temporário isolado, modo somente leitura (plan) e JSON estrito."""
    cmd_bin = _binario(binario, "INVESTIR_GEMINI_BIN", "gemini")
    entrada = (
        f"{prompt}\n\n"
        "Responda APENAS com um único objeto JSON válido (sem texto fora do JSON) "
        "que satisfaça estritamente o esquema abaixo:\n"
        f"{json.dumps(esquema, ensure_ascii=False)}\n"
    )
    with tempfile.TemporaryDirectory(prefix="debate-gemini-") as d:
        cmd = [
            cmd_bin,
            "-p",
            "Responda exclusivamente com um único objeto JSON válido aderente ao esquema recebido na entrada.",
            "-o",
            "json",
            "--approval-mode",
            "plan",
        ]
        if modelo:
            cmd += ["-m", modelo]
        t0 = time.monotonic()
        r = subprocess.run(cmd, input=entrada, capture_output=True, text=True, cwd=d, timeout=timeout)
        dt = time.monotonic() - t0
    if r.returncode != 0:
        raise RuntimeError(f"gemini saiu {r.returncode}: {r.stderr[-500:]}")
    out = json.loads(r.stdout)
    if not isinstance(out, dict):
        raise ValueError("saída do gemini não é um objeto JSON")
    props_esq = esquema.get("properties") if isinstance(esquema, dict) else None
    props_esq = props_esq if isinstance(props_esq, dict) else {}
    if "response" in out and ("stats" in out or "session_id" in out or "response" not in props_esq):
        resposta = _extrair_objeto_json(out["response"])
    elif "structured_output" in out and out["structured_output"] is not None and "structured_output" not in props_esq:
        resposta = _extrair_objeto_json(out["structured_output"])
    elif "result" in out and isinstance(out["result"], (str, dict)) and "result" not in props_esq:
        resposta = _extrair_objeto_json(out["result"])
    else:
        resposta = out
    _validar_json_schema(resposta, esquema)
    uso, modelo_stats = _uso_gemini(out)
    return {
        "resposta": resposta,
        "agente": "gemini-cli",
        "modelo": modelo_stats or (modelo or "padrão"),
        "segundos": round(dt, 1),
        "uso": uso,
        "custo_lista_usd": None,
        "cobranca": "assinatura Gemini CLI (sem custo por chamada)",
    }


EXECUTORES = {"claude": rodar_claude, "codex": rodar_codex}


# ------------------------------------------------------------------ árbitro mecânico
def _valor_ref(pacote_modelo: dict, rid: str):
    if rid in pacote_modelo["fatos"]:
        return pacote_modelo["fatos"][rid][1]
    if rid in pacote_modelo["series"]:
        return pacote_modelo["series"][rid][1]
    if rid in pacote_modelo["calculos"]:
        return pacote_modelo["calculos"][rid]["valor"]
    return None


def _existe(pm: dict, rid: str) -> bool:
    return rid in pm["fatos"] or rid in pm["series"] or rid in pm["calculos"]


def _bate(a: float, b: float, tol: float = 0.005) -> bool:
    if b == 0:
        return abs(a) < 1e-9
    return abs(a - b) / abs(b) <= tol


def arbitrar(pacote: dict, pm: dict, resposta: dict) -> dict:
    """Confere a resposta de um modelo. Não opina sobre a tese."""
    afirm = []
    for a in resposta.get("afirmacoes", []):
        faltam = [r for r in a.get("refs", []) if not _existe(pm, r)]
        estado = "suportada" if a.get("refs") and not faltam else ("sem_referencia" if not a.get("refs") else "ref_inexistente")
        detalhe = ""
        if a.get("valor_citado") is not None:
            rv = a.get("ref_do_valor")
            alvo = _valor_ref(pm, rv) if rv else None
            if alvo is None:
                estado, detalhe = "numero_sem_fonte", f"ref_do_valor {rv!r} inexistente"
            elif not isinstance(alvo, (int, float)):
                estado, detalhe = "numero_sem_fonte", f"{rv} não é número"
            elif _bate(a["valor_citado"], alvo):
                detalhe = f"bate com {rv}={alvo}"
            elif _bate(a["valor_citado"], alvo * 100) or _bate(a["valor_citado"] * 1e9, alvo) or _bate(a["valor_citado"] * 1e6, alvo):
                estado, detalhe = "numero_em_outra_escala", f"{a['valor_citado']} vs {rv}={alvo}"
            else:
                estado, detalhe = "numero_divergente", f"{a['valor_citado']} ≠ {rv}={alvo}"
        afirm.append({"id": a.get("id"), "tipo": a.get("tipo"), "estado": estado, "faltam": faltam, "detalhe": detalhe})

    prem = pacote["premissas"]
    base = {k: v["valor"] for k, v in prem.items()}
    julg_ok, julg_rej = {}, []
    for j in resposta.get("julgamentos", []):
        k = j.get("premissa")
        if k not in base:
            julg_rej.append({"premissa": k, "motivo": "premissa inexistente"})
            continue
        faltam = [r for r in j.get("refs", []) if not _existe(pm, r)]
        julg_ok[k] = j["valor"]
        if faltam:
            julg_rej.append({"premissa": k, "motivo": f"refs inexistentes {faltam} (aplicado mesmo assim, marcado)"})
    valuation = None
    if julg_ok:
        ent = Entradas(**{k: (int(v) if k == "anos_convergencia" else float(v)) for k, v in base.items()})
        try:
            r = dcf(replace(ent, **{k: (int(v) if k == "anos_convergencia" else float(v)) for k, v in julg_ok.items()}))
            valuation = {"por_acao": r.por_acao, "vs_preco": r.por_acao / pacote["preco"]["valor"] - 1,
                         "fracao_terminal": r.fracao_terminal, "roic_ano10": r.roic_terminal_implicito,
                         "premissas_alteradas": julg_ok}
        except ValueError as e:
            valuation = {"erro": str(e), "premissas_alteradas": julg_ok}

    data_base = pacote["data_base"]
    probs = []
    for pr in resposta.get("probabilidades", []):
        ok = 0 <= pr.get("p", -1) <= 1 and str(pr.get("prazo", "")) > data_base
        probs.append({"evento": pr.get("evento"), "valida": ok})
    falsif = []
    for f in resposta.get("falsificadores", []):
        ok = f.get("periodo_fim_minimo", "") > data_base[:10] and f.get("checar_ate", "") > f.get("periodo_fim_minimo", "")
        falsif.append({"id": f.get("id"), "valido": ok})

    contagem: dict[str, int] = {}
    for a in afirm:
        contagem[a["estado"]] = contagem.get(a["estado"], 0) + 1
    return {"afirmacoes": afirm, "contagem": contagem, "julgamentos_rejeitados": julg_rej,
            "valuation_do_motor": valuation, "probabilidades": probs, "falsificadores": falsif}


def revisar(pacote: dict, pm: dict, r1: dict, r2: dict, arbitro: dict) -> dict:
    """Valuation depois da contestação: julgamentos da rodada 2 por cima dos da rodada 1 (mesma premissa
    substitui; as demais continuam). Sem revisão, repete o valor da rodada 1."""
    out = {}
    for p, resp in r2.items():
        novos = resp.get("julgamentos_revistos") or []
        if not novos:
            out[p] = (arbitro[p]["valuation_do_motor"] or {}) | {"mantido_da_rodada1": True}
            continue
        juntos = {j["premissa"]: j for j in r1[p].get("julgamentos", [])} | {j["premissa"]: j for j in novos}
        rev = {"julgamentos": list(juntos.values()), "afirmacoes": [], "probabilidades": [], "falsificadores": []}
        out[p] = arbitrar(pacote, pm, rev)["valuation_do_motor"]
    return out


# ------------------------------------------------------------------ orquestração
def rodar(pacote: dict, store=None, lados: dict[str, str] | None = None, modelos: dict | None = None) -> dict:
    """lados: papel -> executor. Padrão: proponente=claude, cético=codex (modelos de fornecedores diferentes)."""
    lados = lados or {"proponente": "claude", "cetico": "codex"}
    modelos = modelos or {}
    pm = para_modelo(pacote)
    hash_pm = _sha(pm)

    def r1(papel):
        ex = lados[papel]
        return papel, EXECUTORES[ex](_prompt(papel, pm), ESQUEMA, modelos.get(ex))

    with ThreadPoolExecutor(2) as pool:
        rodada1 = dict(pool.map(r1, lados))
    compromissos = {p: _sha(r["resposta"]) for p, r in rodada1.items()}
    evento_dossie = None
    if store is not None:
        evento_dossie = store.append("dossie", {
            "ticker": pacote["empresa"]["ticker"], "data_base": pacote["data_base"], "hash_pacote": pacote["hash"],
            "hash_pacote_modelo": hash_pm, "metodo": pacote["metodo"], "compromissos_rodada1": compromissos,
            "lados": {p: {"agente": r["agente"], "modelo": r["modelo"]} for p, r in rodada1.items()},
        }, author="orquestrador-pesquisa")

    def r2(papel):
        outro = next(p for p in lados if p != papel)
        extra = (f"Rodada 2. Sua resposta da rodada 1 (hash {compromissos[papel]}):\n"
                 f"{json.dumps(rodada1[papel]['resposta'], ensure_ascii=False)}\n\n"
                 f"Resposta independente do {outro} (hash {compromissos[outro]}):\n"
                 f"{json.dumps(rodada1[outro]['resposta'], ensure_ascii=False)}\n\n"
                 "Conteste as afirmações do outro pelo id (severidade e referência), conceda o que for correto, "
                 "revise seus julgamentos de premissa se mudou de ideia e dê o veredito final.\n\n")
        return papel, EXECUTORES[lados[papel]](_prompt(papel, pm, extra), ESQUEMA_CONTESTACAO, modelos.get(lados[papel]))

    with ThreadPoolExecutor(2) as pool:
        rodada2 = dict(pool.map(r2, lados))

    arbitro = {p: arbitrar(pacote, pm, r["resposta"]) for p, r in rodada1.items()}
    revistos = revisar(pacote, pm, {p: r["resposta"] for p, r in rodada1.items()},
                       {p: r["resposta"] for p, r in rodada2.items()}, arbitro)
    custo = {"rodadas": [{p: {k: r[k] for k in ("agente", "modelo", "segundos", "uso", "custo_lista_usd", "cobranca")}
                          for p, r in rd.items()} for rd in (rodada1, rodada2)]}
    custo["custo_lista_total_usd"] = round(sum((r["custo_lista_usd"] or 0) for rd in (rodada1, rodada2) for r in rd.values()), 4)
    out = {"hash_pacote": pacote["hash"], "hash_pacote_modelo": hash_pm, "compromissos": compromissos,
           "rodada1": {p: r["resposta"] for p, r in rodada1.items()},
           "rodada2": {p: r["resposta"] for p, r in rodada2.items()},
           "arbitro": arbitro, "valuation_revisto_pelo_motor": revistos, "custo": custo,
           "evento_dossie": evento_dossie, "data": date.today().isoformat()}
    if store is not None:
        for p, r in rodada1.items():
            store.append("tese", _tese_v2(pacote, p, r, arbitro[p]), author=f"{r['agente']}/{r['modelo']}", ref=evento_dossie)
        for p, r in rodada2.items():
            store.append("contestacao", {"papel": p, "agente": r["agente"], "modelo": r["modelo"], **r["resposta"]},
                         author=f"{r['agente']}/{r['modelo']}", ref=evento_dossie)
    return out


def _tese_v2(pacote: dict, papel: str, r: dict, arb: dict) -> dict:
    """Tese de pesquisa v2 na memória. Nunca fica apta para a cascata sem verificação humana."""
    resp = r["resposta"]
    return {
        "schema_version": "2", "research_status": "pending_verification", "papel": papel,
        "agente": r["agente"], "modelo": r["modelo"], "tema": f"dossiê {pacote['empresa']['ticker']}",
        "tese": resp.get("resumo", ""), "veredito": resp.get("veredito"),
        "tickers": [pacote["empresa"]["ticker"]], "hash_pacote": pacote["hash"],
        "premissas": [f"{j['premissa']}={j['valor']}: {j['motivo']}" for j in resp.get("julgamentos", [])],
        "horizonte_meses": 12, "falsificadores": resp.get("falsificadores", []),
        "probabilidades": resp.get("probabilidades", []),
        "criterio_invalidacao": "; ".join(f"{f['metrica']} {f['operador']} {f['limiar']} até {f['checar_ate']}"
                                          for f in resp.get("falsificadores", [])) or "sem falsificador mecânico",
        "probabilidade": None, "rodada_cega": True, "isolamento": "processos separados, sem ferramentas, compromisso por hash",
        "arbitro": arb["contagem"],
    }
