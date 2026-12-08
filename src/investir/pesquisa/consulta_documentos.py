"""Consulta de versões e diff determinístico de documentos CVM/SEC.

Quem chama com uma conexão de `banco.abrir_leitura()` não cria pasta nem arquivo:
o diff reprocessa bytes já gravados e devolve provas, recusas e lacunas.
A gravação continua só em `documentos.registrar_versao`, pela CLI da pesquisa.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from typing import Any

from . import artefatos, documentos as doc, mudancas as mud
from . import dossie

_REF_VERSAO = re.compile(r"^v?(\d+)$")
_STATUS_SAIDA_1 = frozenset({
    "versao_inexistente",
    "versao_unica",
    "sem_versoes",
    "entrada_invalida",
    "versao_fora_do_corte",
    "emissor_desconhecido",
})
_MUDANCA = frozenset({"alterada", "adicionada", "removida"})


def resolver_emissor(c: sqlite3.Connection | None, identificador: str, *, em: date | None = None) -> str:
    """Emissor canônico a partir de `cvm:`/`sec:` ou de um ticker no cadastro local."""
    bruto = (identificador or "").strip()
    if not bruto:
        raise ValueError("informe o emissor ou o ticker")
    if bruto.lower().startswith(("cvm:", "sec:")):
        return doc.validar_emissor(bruto)[0]
    if c is None:
        raise LookupError("base ausente")
    try:
        emp = dossie.resolver_empresa(c, bruto, em=em)
    except (dossie.EmpresaNaoEncontrada, dossie.EmpresaAmbigua) as exc:
        raise LookupError(str(exc)) from None
    if not str(emp.emissor).startswith(("cvm:", "sec:")):
        raise ValueError(f"{emp.emissor} não é emissor CVM ou SEC")
    return doc.validar_emissor(emp.emissor)[0]


def serializar_versao(v: doc.DocumentoVersao) -> dict[str, Any]:
    return {
        "id": v.id,
        "versao": v.versao,
        "documento": v.documento,
        "documento_tipo": v.documento_tipo,
        "titulo": v.titulo,
        "publicado_em": v.publicado_em,
        "periodo": {"inicio": v.periodo_inicio, "fim": v.periodo_fim, "tipo": v.periodo_tipo},
        "artefato_sha256": v.artefato_sha256,
        "url": v.url,
        "formato": v.formato,
        "secoes_count": v.secoes_count,
    }


def _lacuna(codigo: str, motivo: str, *, secao_id: str | None = None,
            pergunta: str | None = None, categoria: str | None = None) -> dict[str, Any]:
    return {
        "codigo": codigo,
        "motivo": motivo,
        "secao_id": secao_id,
        "pergunta": pergunta or motivo,
        "categoria": categoria,
    }


def _juntar_lacunas(*listas: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    vistos: set[tuple] = set()
    for lista in listas:
        for item in lista or []:
            if isinstance(item, str):
                item = _lacuna("lacuna", item)
            elif not isinstance(item, dict):
                item = _lacuna("lacuna", str(item))
            chave = (item.get("codigo"), item.get("motivo"), item.get("secao_id"))
            if not item.get("motivo") or chave in vistos:
                continue
            vistos.add(chave)
            out.append({
                "codigo": str(item.get("codigo") or "lacuna"),
                "motivo": str(item["motivo"]),
                "secao_id": item.get("secao_id"),
                "pergunta": str(item.get("pergunta") or item["motivo"]),
                "categoria": item.get("categoria"),
            })
    return out


def _esqueleto(**extras: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "modo": "deterministico",
        "chamadas_modelo": 0,
        "compativel": False,
        "status": "ok",
        "diff_hash": None,
        "emissor": None,
        "documento": None,
        "motivo": "",
        "tipo_comparacao": None,
        "versao_anterior": None,
        "versao_atual": None,
        "resumo": None,
        "secoes_alteradas": [],
        "mudancas_materiais": [],
        "guidance_comparacoes": [],
        "recusas": [],
        "secoes_nao_lidas": [],
        "lacunas": [],
    }
    base.update(extras)
    return base


def base_ausente_lista(documento: str | None = None, ate: date | None = None) -> dict[str, Any]:
    motivo = "A base pesquisa.sqlite não está neste ambiente. Nada foi criado."
    return {
        "modo": "deterministico",
        "chamadas_modelo": 0,
        "emissor": None,
        "documento": documento,
        "ate": ate.isoformat() if ate else None,
        "versoes": [],
        "lacunas": [_lacuna("base_ausente", motivo)],
    }


def base_ausente_diff() -> dict[str, Any]:
    motivo = "A base pesquisa.sqlite não está neste ambiente. Nada foi criado."
    return _esqueleto(status="base_ausente", motivo=motivo, lacunas=[_lacuna("base_ausente", motivo)])


def erro_diff(mensagem: str, *, status: str = "entrada_invalida", emissor: str | None = None) -> dict[str, Any]:
    return _esqueleto(
        status=status,
        emissor=emissor,
        motivo=mensagem,
        lacunas=[_lacuna(status, mensagem)],
    )


def codigo_diff(payload: dict[str, Any]) -> int:
    """0 quando o diff foi calculado (inclusive período incompatível); 1 em entrada ou versão ausente."""
    return 1 if payload.get("status") in _STATUS_SAIDA_1 else 0


def validar_data(valor: str | date | None, nome: str) -> date | None:
    if valor is None or valor == "":
        return None
    if isinstance(valor, date):
        return valor
    texto = str(valor).strip()
    try:
        return date.fromisoformat(texto)
    except ValueError:
        raise ValueError(f"{nome} deve estar em YYYY-MM-DD") from None


def validar_max_secoes(valor: int | None) -> int | None:
    if valor is None:
        return None
    if isinstance(valor, bool) or not isinstance(valor, int) or valor < 0:
        raise ValueError("max_secoes deve ser inteiro >= 0")
    return valor


def listar_consulta(
    c: sqlite3.Connection,
    emissor: str,
    *,
    documento: str | None = None,
    ate: date | None = None,
) -> dict[str, Any]:
    versoes = doc.listar_versoes(c, emissor, documento, ate=ate)
    lacunas = []
    if not versoes:
        lacunas.append(_lacuna(
            "sem_versoes",
            "Nenhuma versão de documento armazenada para este emissor no corte pedido.",
        ))
    return {
        "modo": "deterministico",
        "chamadas_modelo": 0,
        "emissor": emissor,
        "documento": documento,
        "ate": ate.isoformat() if ate else None,
        "versoes": [serializar_versao(v) for v in versoes],
        "lacunas": lacunas,
    }


def _ler_secoes(c: sqlite3.Connection, v: doc.DocumentoVersao) -> list[doc.SecaoNormalizada]:
    bruto = artefatos.ler(c, v.artefato_sha256)
    rotulo = doc._rotulo_documento(v.documento_tipo, v.documento)
    return doc.normalizar_secoes(bruto, formato=v.formato, documento_rotulo=rotulo)


def _unidade_prova(provas: list[dict[str, Any]], secao_id: str, trecho: str | None) -> str | None:
    if not trecho:
        return None
    for prova in provas:
        if prova.get("secao_id") != secao_id:
            continue
        outro = prova.get("trecho") or ""
        if outro and (outro in trecho or trecho in outro):
            return prova.get("unidade")
    return None


def _secoes_alteradas(diff: dict[str, Any], mudancas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    provas_mat: list[dict[str, Any]] = []
    for mudanca in mudancas:
        for chave in ("prova_anterior", "prova_atual"):
            prova = mudanca.get(chave)
            if isinstance(prova, dict):
                provas_mat.append(prova)
    saida = []
    for sec in diff.get("secoes") or []:
        if sec.get("status") not in _MUDANCA:
            continue
        provas = []
        for hunk in sec.get("hunks") or []:
            for lado, chave_trecho, chave_ctx in (
                ("anterior", "trecho_anterior", "contexto_anterior"),
                ("atual", "trecho_atual", "contexto_atual"),
            ):
                trecho = hunk.get(chave_trecho)
                prova = hunk.get(f"prova_{lado}")
                if not trecho and not prova:
                    continue
                ctx = hunk.get(chave_ctx) or trecho
                provas.append({
                    "lado": lado,
                    "trecho": trecho,
                    "artefato_sha256": (prova or {}).get("artefato_sha256"),
                    "secao_id": (prova or {}).get("secao_id") or sec.get("secao_id"),
                    "pagina": (prova or {}).get("pagina"),
                    "localizador": (prova or {}).get("localizador")
                    or sec.get(f"localizador_{lado}")
                    or sec.get("localizador_atual")
                    or sec.get("localizador_anterior"),
                    "periodo": (prova or {}).get("periodo"),
                    "unidade": _unidade_prova(provas_mat, str(sec.get("secao_id") or ""), trecho),
                    "contexto": ctx,
                })
        saida.append({
            "secao_id": sec.get("secao_id"),
            "status": sec.get("status"),
            "categoria": sec.get("categoria"),
            "titulo_anterior": sec.get("titulo_anterior"),
            "titulo_atual": sec.get("titulo_atual"),
            "pagina_anterior": sec.get("pagina_anterior"),
            "pagina_atual": sec.get("pagina_atual"),
            "localizador_anterior": sec.get("localizador_anterior"),
            "localizador_atual": sec.get("localizador_atual"),
            "hunks": [
                {
                    "operacao": h.get("operacao"),
                    "trecho_anterior": h.get("trecho_anterior"),
                    "trecho_atual": h.get("trecho_atual"),
                }
                for h in sec.get("hunks") or []
            ],
            "provas": provas,
        })
    return saida


def _diff_recusa_artefato(diff: dict[str, Any], base: doc.DocumentoVersao, atual: doc.DocumentoVersao,
                          extras: list[dict[str, Any]]) -> dict[str, Any]:
    motivo = "Artefato inválido ou ausente. O texto do arquivo não foi exibido."
    return _esqueleto(
        status="artefato_invalido",
        emissor=base.emissor,
        documento=base.documento if base.documento == atual.documento else None,
        motivo=motivo,
        diff_hash=diff.get("diff_hash"),
        versao_anterior=serializar_versao(base),
        versao_atual=serializar_versao(atual),
        resumo=diff.get("resumo"),
        recusas=[{
            "codigo": "hash_incompativel",
            "motivo": motivo,
            "secao_id": None,
            "item_resumo": "artefato",
        }],
        lacunas=_juntar_lacunas([_lacuna("artefato_invalido", motivo)], extras),
        secoes_nao_lidas=list(diff.get("secoes_nao_lidas") or []),
    )


def diff_par(
    c: sqlite3.Connection,
    base: doc.DocumentoVersao,
    atual: doc.DocumentoVersao,
    *,
    max_secoes: int | None = None,
    em: date | None = None,
    lacunas_extra: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Diff + mudanças materiais + guidance contra fatos, sem modelo e sem gravar."""
    extras = list(lacunas_extra or [])
    if base.emissor != atual.emissor or base.documento != atual.documento:
        motivo = (
            f"As versões não são do mesmo documento "
            f"({base.documento} v{base.versao} e {atual.documento} v{atual.versao})."
        )
        return _esqueleto(
            status="documento_diferente",
            emissor=base.emissor if base.emissor == atual.emissor else None,
            motivo=motivo,
            versao_anterior=serializar_versao(base),
            versao_atual=serializar_versao(atual),
            lacunas=_juntar_lacunas([_lacuna("documento_diferente", motivo)], extras),
        )
    try:
        max_secoes = validar_max_secoes(max_secoes)
    except ValueError as exc:
        return erro_diff(str(exc), emissor=base.emissor)
    data_em = em or date.today()
    diff = doc.diff_versoes(c, base.id, atual.id, max_secoes=max_secoes)
    secoes_ant: list[doc.SecaoNormalizada] = []
    secoes_atu: list[doc.SecaoNormalizada] = []
    if diff.get("compativel"):
        try:
            secoes_ant = _ler_secoes(c, base)
            secoes_atu = _ler_secoes(c, atual)
        except (OSError, ValueError, KeyError, FileNotFoundError):
            return _diff_recusa_artefato(diff, base, atual, extras)
    try:
        analise = mud.analisar_diff_materiais(
            diff,
            versao_anterior=base,
            secoes_anteriores=secoes_ant,
            versao_atual=atual,
            secoes_atuais=secoes_atu,
            max_secoes=max_secoes,
        )
    except (OSError, ValueError, KeyError, FileNotFoundError):
        return _diff_recusa_artefato(diff, base, atual, extras)
    comparacoes = [
        mud.comparar_guidance_com_realizado(c, g, em=data_em).model_dump(mode="json")
        for g in analise.guidances
    ]
    mudancas = [m.model_dump(mode="json") for m in analise.mudancas]
    recusas = [r.model_dump(mode="json") for r in analise.recusadas]
    lacunas_diff = [
        _lacuna(str(diff.get("status") or "lacuna"), texto) if isinstance(texto, str) else texto
        for texto in (diff.get("lacunas") or [])
    ]
    lacunas_an = [x.model_dump(mode="json") for x in analise.lacunas]
    compativel = bool(diff.get("compativel")) and analise.compativel
    return _esqueleto(
        compativel=compativel,
        status=str(diff.get("status") or analise.status),
        diff_hash=diff.get("diff_hash"),
        emissor=base.emissor,
        documento=base.documento,
        motivo=str(diff.get("motivo") or ""),
        tipo_comparacao=diff.get("tipo_comparacao"),
        versao_anterior=serializar_versao(base),
        versao_atual=serializar_versao(atual),
        resumo=diff.get("resumo"),
        secoes_alteradas=_secoes_alteradas(diff, mudancas) if compativel else [],
        mudancas_materiais=mudancas if compativel else [],
        guidance_comparacoes=comparacoes if compativel else [],
        recusas=recusas,
        secoes_nao_lidas=list(analise.secoes_nao_lidas or diff.get("secoes_nao_lidas") or []),
        lacunas=_juntar_lacunas(lacunas_diff, lacunas_an, extras),
    )


def _achar_versao(versoes: list[doc.DocumentoVersao], ref: str) -> tuple[doc.DocumentoVersao | None, str | None]:
    ref = ref.strip()
    por_id = [v for v in versoes if v.id == ref]
    if por_id:
        return por_id[0], None
    m = _REF_VERSAO.fullmatch(ref)
    if not m:
        return None, None
    n = int(m.group(1))
    hits = [v for v in versoes if v.versao == n]
    if len(hits) == 1:
        return hits[0], None
    if len(hits) > 1:
        return None, f"A versão {n} existe em mais de um documento; informe o documento."
    return None, None


def _chave_documento(versoes: list[doc.DocumentoVersao], nome: str) -> tuple:
    grupo = [v for v in versoes if v.documento == nome]
    return (max(v.publicado_em for v in grupo), max(v.versao for v in grupo), nome)


def escolher_par(versoes: list[doc.DocumentoVersao]) -> tuple[doc.DocumentoVersao | None, doc.DocumentoVersao | None, list[str]]:
    """Par compatível mais recente. Sem par compatível, devolve as duas últimas e a lista fica vazia."""
    vs = sorted(versoes, key=lambda v: (v.versao, v.publicado_em, v.id))
    if len(vs) < 2:
        return (vs[-1] if vs else None), None, []
    for j in range(len(vs) - 1, 0, -1):
        for i in range(j - 1, -1, -1):
            comp = doc.verificar_compatibilidade_periodos(vs[i], vs[j])
            if not comp.compativel:
                continue
            extras = []
            for k in range(j + 1, len(vs)):
                posterior = doc.verificar_compatibilidade_periodos(vs[j], vs[k])
                if not posterior.compativel:
                    extras.append(
                        f"{posterior.motivo} A versão {vs[k].versao} ficou fora do par compatível mais recente."
                    )
            return vs[i], vs[j], extras
    return vs[-2], vs[-1], []


def _resolver_explicita(
    ref: str,
    visiveis: list[doc.DocumentoVersao],
    todas: list[doc.DocumentoVersao],
    *,
    ate: date | None,
    papel: str,
) -> tuple[doc.DocumentoVersao | None, dict[str, Any] | None]:
    achado, erro = _achar_versao(visiveis, ref)
    if erro:
        return None, erro_diff(erro)
    if achado is not None:
        return achado, None
    if ate is not None:
        fora, erro_fora = _achar_versao(todas, ref)
        if erro_fora:
            return None, erro_diff(erro_fora)
        if fora is not None and fora.publicado_em > ate.isoformat():
            msg = (
                f"A versão {fora.versao} de {fora.documento} foi publicada em {fora.publicado_em}, "
                f"depois do corte {ate.isoformat()}. Ela não entra na comparação."
            )
            return None, erro_diff(msg, status="versao_fora_do_corte", emissor=fora.emissor)
    msg = f"Versão {papel} não encontrada ({ref})."
    return None, erro_diff(msg, status="versao_inexistente")


def diff_consulta(
    c: sqlite3.Connection,
    emissor: str,
    *,
    documento: str | None = None,
    anterior: str | None = None,
    atual: str | None = None,
    max_secoes: int | None = None,
    em: date | None = None,
    ate: date | None = None,
) -> dict[str, Any]:
    try:
        max_secoes = validar_max_secoes(max_secoes)
    except ValueError as exc:
        return erro_diff(str(exc), emissor=emissor)
    if bool(anterior) != bool(atual):
        return erro_diff("informe as duas versões (--anterior e --atual) ou nenhuma, para usar o par mais recente")
    corte = ate if ate is not None else em
    try:
        todas = doc.listar_versoes(c, emissor, documento)
        visiveis = doc.listar_versoes(c, emissor, documento, ate=corte)
    except sqlite3.OperationalError:
        raise
    if anterior and atual:
        base, err_b = _resolver_explicita(anterior, visiveis, todas, ate=corte, papel="anterior")
        if err_b:
            err_b["emissor"] = emissor
            return err_b
        nova, err_a = _resolver_explicita(atual, visiveis, todas, ate=corte, papel="atual")
        if err_a:
            err_a["emissor"] = emissor
            return err_a
        assert base is not None and nova is not None
        return diff_par(c, base, nova, max_secoes=max_secoes, em=em or date.today())

    if not visiveis:
        return erro_diff(
            "Nenhuma versão de documento armazenada para este emissor no corte pedido.",
            status="sem_versoes",
            emissor=emissor,
        )
    nomes = sorted({v.documento for v in visiveis}, key=lambda n: _chave_documento(visiveis, n))
    escolhido = nomes[-1]
    grupo = [v for v in visiveis if v.documento == escolhido]
    outros = [n for n in nomes if n != escolhido]
    aviso = []
    if outros and not documento:
        aviso.append(_lacuna(
            "outros_documentos",
            "Há outros documentos versionados não comparados neste resultado: "
            + ", ".join(outros)
            + ". Informe o documento para escolhê-los.",
        ))
    if len(grupo) < 2:
        unico = serializar_versao(grupo[0])
        msg = (
            f"Há só a versão {unico['versao']} de {unico['documento']} "
            f"(publicada em {unico['publicado_em']}). Falta outra versão para comparar. "
            "Nenhum número foi inferido."
        )
        return _esqueleto(
            status="versao_unica",
            emissor=emissor,
            documento=escolhido,
            motivo=msg,
            versao_atual=unico,
            lacunas=_juntar_lacunas([_lacuna("versao_unica", msg)], aviso),
        )
    base, nova, extras_txt = escolher_par(grupo)
    assert base is not None and nova is not None
    extras = [_lacuna("periodo_incompativel", t) for t in extras_txt]
    return diff_par(
        c, base, nova, max_secoes=max_secoes, em=em or date.today(), lacunas_extra=aviso + extras,
    )


def painel_empresa(c: sqlite3.Connection, emissor: str, *, em: date | None = None) -> dict[str, Any] | None:
    """Pares compatíveis mais recentes de cada documento, ou None se não houver versão visível."""
    try:
        emissor_c = doc.validar_emissor(emissor)[0]
    except ValueError:
        return None
    data_em = em or date.today()
    versoes = doc.listar_versoes(c, emissor_c, ate=data_em)
    if not versoes:
        return None
    nomes = sorted({v.documento for v in versoes}, key=lambda n: _chave_documento(versoes, n), reverse=True)
    pares = []
    for nome in nomes:
        grupo = [v for v in versoes if v.documento == nome]
        if len(grupo) < 2:
            unico = serializar_versao(grupo[0])
            msg = (
                f"Há só a versão {unico['versao']} de {unico['documento']} "
                f"(publicada em {unico['publicado_em']}). Falta outra versão para comparar. "
                "Nenhum número foi inferido."
            )
            pares.append(_esqueleto(
                status="versao_unica",
                emissor=emissor_c,
                documento=nome,
                motivo=msg,
                versao_atual=unico,
                lacunas=[_lacuna("versao_unica", msg)],
            ))
            continue
        base, nova, extras_txt = escolher_par(grupo)
        assert base is not None and nova is not None
        extras = [_lacuna("periodo_incompativel", t) for t in extras_txt]
        pares.append(diff_par(c, base, nova, em=data_em, lacunas_extra=extras))
    alteradas = []
    for par in pares:
        if not par.get("compativel"):
            continue
        alteradas.extend(par.get("secoes_alteradas") or [])
    rotulos = []
    for par in pares:
        if par.get("compativel") and par.get("secoes_alteradas"):
            nome = par.get("documento")
            if nome and nome not in rotulos:
                rotulos.append(nome)
    return {
        "modo": "deterministico",
        "chamadas_modelo": 0,
        "emissor": emissor_c,
        "versoes": [serializar_versao(v) for v in versoes],
        "pares": pares,
        "tem_mudanca": bool(alteradas),
        "n_secoes_alteradas": len(alteradas),
        "rotulos": rotulos,
    }


def texto_versoes(payload: dict[str, Any]) -> str:
    linhas = []
    if payload.get("emissor"):
        linhas.append(f"{payload['emissor']} · {len(payload.get('versoes') or [])} versão(ões)")
    for v in payload.get("versoes") or []:
        per = v.get("periodo") or {}
        ini = per.get("inicio") or "—"
        linhas.append(
            f"  v{v['versao']} {v['documento']} publicado {v['publicado_em']} "
            f"período {ini}..{per.get('fim')} ({per.get('tipo')}) sha {v['artefato_sha256']}"
        )
    for lac in payload.get("lacunas") or []:
        linhas.append("Lacuna: " + (lac if isinstance(lac, str) else str(lac.get("motivo") or lac)))
    return "\n".join(linhas) if linhas else "Nenhuma versão."


def _linha_prova(prova: dict[str, Any]) -> str:
    per = prova.get("periodo")
    return (
        f"  prova {prova.get('lado')} trecho={prova.get('trecho')!r} "
        f"hash={prova.get('artefato_sha256')} seção={prova.get('secao_id')} "
        f"página={prova.get('pagina')} localizador={prova.get('localizador')} "
        f"período={per} unidade={prova.get('unidade')}"
    )


def texto_diff(payload: dict[str, Any]) -> str:
    linhas = [
        f"Compatível: {'sim' if payload.get('compativel') else 'não'}",
        f"Situação: {payload.get('status')} · modo {payload.get('modo')}",
    ]
    if payload.get("diff_hash"):
        linhas.append(f"diff_hash {payload['diff_hash']}")
    if payload.get("motivo"):
        linhas.append(str(payload["motivo"]))
    for sec in payload.get("secoes_alteradas") or []:
        linhas.append(
            f"Seção {sec.get('secao_id')} [{sec.get('status')}] categoria={sec.get('categoria')} "
            f"página={sec.get('pagina_atual') or sec.get('pagina_anterior')}"
        )
        for prova in sec.get("provas") or []:
            linhas.append(_linha_prova(prova))
    for mudanca in payload.get("mudancas_materiais") or []:
        linhas.append(
            f"Mudança {mudanca.get('categoria')} {mudanca.get('tipo_mudanca')}: {mudanca.get('resumo')}"
        )
    for recusa in payload.get("recusas") or []:
        linhas.append(f"Recusa {recusa.get('codigo')}: {recusa.get('motivo')}")
    for lac in payload.get("lacunas") or []:
        linhas.append("Lacuna: " + (lac if isinstance(lac, str) else str(lac.get("motivo") or lac)))
    for sec in payload.get("secoes_nao_lidas") or []:
        linhas.append(f"Seção não lida: {sec.get('secao_id')} ({sec.get('titulo') or sec.get('categoria')})")
    for comp in payload.get("guidance_comparacoes") or []:
        g = comp.get("guidance") or {}
        linhas.append(f"Guidance {g.get('metrica')}: {comp.get('status')}. {comp.get('motivo') or ''}")
    return "\n".join(linhas)
