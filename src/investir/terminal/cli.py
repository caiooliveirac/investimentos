"""Comandos locais de ingestão, consulta e oficina do terminal."""

import argparse
import json
import sqlite3
from contextlib import ExitStack
from datetime import date
from pathlib import Path

from .. import execucoes
from ..pesquisa import banco as pesquisa
from ..pesquisa import consulta_documentos as cdocs
from ..teses import oficina
from . import banco, cadeias, carga, explorador, falsificadores
from .modelo import NAO_E_RECOMENDACAO
from .sementes import _gravar_fixture, importar_arquivo


def _limite_positivo(valor):
    n = int(valor)
    if n < 1:
        raise argparse.ArgumentTypeError("o limite deve ser positivo")
    return n


def _parser():
    parser = argparse.ArgumentParser(prog="investir-terminal")
    parser.add_argument("--json", action="store_true", dest="json_global")
    grupos = parser.add_subparsers(dest="grupo", required=True)

    cadeia = grupos.add_parser("cadeia").add_subparsers(dest="comando", required=True)
    importar = cadeia.add_parser("importar")
    importar.add_argument("arquivo", type=Path)
    importar.add_argument("--offline", action="store_true")
    no = cadeia.add_parser("no")
    no.add_argument("no_id")
    caminho = cadeia.add_parser("caminho")
    caminho.add_argument("origem")
    caminho.add_argument("destino")
    gargalos = cadeia.add_parser("gargalos")
    gargalos.add_argument("tema_id")
    expostas = cadeia.add_parser("expostas")
    expostas.add_argument("tema_id")
    consultas = [no, caminho, gargalos, expostas]

    tema = grupos.add_parser("tema").add_subparsers(dest="comando", required=True)
    ver = tema.add_parser("ver")
    ver.add_argument("tema_id")
    ver.add_argument("--desde", type=date.fromisoformat)
    consultas.append(ver)
    rascunho = tema.add_parser("rascunho")
    rascunho.add_argument("tema_id")
    rascunho.add_argument("ticker")

    falsificadores_ = grupos.add_parser("falsificadores").add_subparsers(dest="comando", required=True)
    checar = falsificadores_.add_parser("checar")
    checar.add_argument("--sujeito")
    checar.add_argument("--registrar-rodada", action="store_true", help="registra o resumo operacional da checagem")

    _parser_entrega2(grupos)
    _parser_documentos(grupos)

    for cmd in consultas:
        cmd.add_argument("--data", type=date.fromisoformat)
    for cmd in [*consultas, importar, rascunho, checar]:
        cmd.add_argument("--json", action="store_true")
    return parser


def _parser_entrega2(grupos):
    universo_ = grupos.add_parser("universo").add_subparsers(dest="comando", required=True)
    carregar = universo_.add_parser("carregar", help="carrega o universo BR (CVM/FCA) e EUA (SEC)")
    carregar.add_argument("--br", action="store_true")
    carregar.add_argument("--eua", action="store_true")
    carregar.add_argument("--ano-fca", type=int)
    carregar.add_argument("--ano-receita-eua", type=int)
    sic = universo_.add_parser("sic", help="preenche SIC/setor dos emissores EUA pela SEC")
    sic.add_argument("--limite", type=_limite_positivo, default=200)
    universo_.add_parser("contagem")
    rotina = grupos.add_parser("carga", help="atualiza universo, SIC e sementes; registra cada etapa")
    rotina.add_argument("--ano-fca", type=int)
    rotina.add_argument("--ano-receita-eua", type=int)
    rotina.add_argument("--limite-sic", type=_limite_positivo, default=200)
    rotina.add_argument("--sementes", type=Path, default=carga.PASTA_SEMENTES)
    rotina.add_argument("--json", action="store_true")

    for nome in ("descobrir", "investigar"):
        p = grupos.add_parser(nome)
        p.add_argument("pergunta")
        p.add_argument("--universo", choices=["br", "eua", "br_eua"], default="br_eua")
        p.add_argument("--limite", type=int, default=10)
        p.add_argument("--data", type=date.fromisoformat)
        p.add_argument("--json", action="store_true")
        if nome == "investigar":
            p.add_argument("--profundidade", choices=["triagem", "completa"], default="triagem")
            p.add_argument("--agora", action="store_true", help="processa a fila em seguida (sem esperar o timer)")
    trabalhar = grupos.add_parser("trabalhar")
    trabalhar.add_argument("--limite", type=int, default=3)
    custos = grupos.add_parser("custos")
    custos.add_argument("--desde")
    inv = grupos.add_parser("investigacao").add_subparsers(dest="comando", required=True)
    for nome in ("status", "consultar", "cancelar"):
        inv.add_parser(nome).add_argument("investigacao_id", type=int)
    inv.add_parser("listar").add_argument("--limite", type=int, default=10)
    voz = inv.add_parser("voz")
    voz.add_argument("--id", type=int, dest="investigacao_id")
    voz.add_argument("--desde")
    for g in (carregar, sic, trabalhar, custos):
        g.add_argument("--json", action="store_true")


def _parser_documentos(grupos):
    """Somente leitura: não cria nem escreve em pesquisa/."""
    docs = grupos.add_parser("documentos", help="versões e diff de documentos oficiais já gravados")
    sub = docs.add_subparsers(dest="comando", required=True)
    ver = sub.add_parser("versoes", help="lista versões armazenadas")
    ver.add_argument("emissor_ou_ticker")
    ver.add_argument("--documento")
    dif = sub.add_parser("diff", help="diff determinístico entre duas versões")
    dif.add_argument("emissor_ou_ticker")
    dif.add_argument("--documento")
    dif.add_argument("--anterior")
    dif.add_argument("--atual")
    dif.add_argument("--max-secoes", type=int, default=None)
    for cmd in (ver, dif):
        cmd.add_argument("--data", help="corte de publicação YYYY-MM-DD; no diff, também a data-base do guidance")
        cmd.add_argument("--json", action="store_true")


def _documentos_main(args) -> int:
    como_json = bool(args.json or args.json_global)
    try:
        data = cdocs.validar_data(args.data, "--data")
        c = pesquisa.abrir_leitura()
        try:
            if c is None:
                payload = cdocs.base_ausente_lista(getattr(args, "documento", None), data) if args.comando == "versoes" \
                    else cdocs.base_ausente_diff()
            else:
                try:
                    emissor = cdocs.resolver_emissor(c, args.emissor_ou_ticker, em=data)
                except LookupError as exc:
                    payload = cdocs.erro_diff(str(exc), status="emissor_desconhecido")
                    _emitir_doc(payload, como_json, args.comando)
                    return 1
                except ValueError as exc:
                    payload = cdocs.erro_diff(str(exc))
                    _emitir_doc(payload, como_json, args.comando)
                    return 1
                if args.comando == "versoes":
                    payload = cdocs.listar_consulta(c, emissor, documento=args.documento, ate=data)
                else:
                    payload = cdocs.diff_consulta(
                        c, emissor, documento=args.documento, anterior=args.anterior, atual=args.atual,
                        max_secoes=args.max_secoes, em=data,
                    )
        finally:
            if c is not None:
                c.close()
    except ValueError as exc:
        payload = cdocs.erro_diff(str(exc))
        _emitir_doc(payload, como_json, args.comando)
        return 1
    _emitir_doc(payload, como_json, args.comando)
    if args.comando == "versoes":
        return 1 if payload.get("lacunas") and payload.get("status") == "emissor_desconhecido" else 0
    return cdocs.codigo_diff(payload)


def _emitir_doc(payload: dict, como_json: bool, comando: str) -> None:
    if como_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    elif comando == "versoes":
        print(cdocs.texto_versoes(payload))
    else:
        print(cdocs.texto_diff(payload))


def _sem_investigacao(inv_id: int) -> dict:
    return {"id": inv_id, "estado": None, "fala": f"Não encontrei a investigação {inv_id}."}


def _executar_entrega2_leitura(args):
    from . import consulta, investigacoes, modelos, scout

    with ExitStack() as recursos:
        c = banco.abrir_leitura()
        if c is not None:
            recursos.callback(c.close)
        if args.grupo == "universo":
            if c is None:
                return {}
            try:
                return carga.situacao(c)
            except sqlite3.OperationalError:
                return {}
        if args.grupo == "custos":
            if c is None:
                return modelos.custos(None, args.desde)
            try:
                return modelos.custos(c, args.desde)
            except sqlite3.OperationalError:
                return modelos.custos(None, args.desde)
        if args.grupo == "descobrir":
            if c is None:
                q = consulta.restringir(consulta.interpretar(args.pergunta, None), args.universo)
                return {
                    "filtro_aplicado": scout.regra(q),
                    "consulta": q.model_dump(mode="json"),
                    "candidatos": [],
                    "excluidos": [],
                    "fora_do_universo": [],
                    "lacunas": ["O terminal ainda não tem dados."],
                    "as_of": (args.data or date.today()).isoformat(),
                    "fala": "O terminal ainda não tem dados.",
                    "nao_e_recomendacao": NAO_E_RECOMENDACAO,
                }
            cp = investigacoes._abrir_pesquisa()
            if cp is not None:
                recursos.callback(cp.close)
            dados = investigacoes._dados(args.data)
            recursos.callback(investigacoes._fechar_dados, dados)
            try:
                q = consulta.restringir(consulta.interpretar(args.pergunta, c), args.universo)
                r = scout.triar(c, q, args.data, args.limite, cp, dados)
            except sqlite3.OperationalError:
                q = consulta.restringir(consulta.interpretar(args.pergunta, None), args.universo)
                return {
                    "filtro_aplicado": scout.regra(q),
                    "consulta": q.model_dump(mode="json"),
                    "candidatos": [],
                    "excluidos": [],
                    "fora_do_universo": [],
                    "lacunas": ["O terminal ainda não tem dados."],
                    "as_of": (args.data or date.today()).isoformat(),
                    "fala": "O terminal ainda não tem dados.",
                    "nao_e_recomendacao": NAO_E_RECOMENDACAO,
                }
            return r | {"consulta": q.model_dump(mode="json"),
                        "candidatos": [x.model_dump(mode="json") for x in r["candidatos"]]}
        # investigacao: status | consultar | listar | voz
        if c is None:
            if args.comando == "status":
                return _sem_investigacao(args.investigacao_id)
            if args.comando == "consultar":
                st = _sem_investigacao(args.investigacao_id)
                return {"id": args.investigacao_id, "estado": None, "status": st, "resultado": None,
                        "fala": st["fala"] + " Resultado ainda não disponível.",
                        "nao_e_recomendacao": NAO_E_RECOMENDACAO}
            if args.comando == "listar":
                return []
            if args.investigacao_id is not None:
                return {"id": args.investigacao_id, "fala": f"Não encontrei a investigação {args.investigacao_id}."}
            return {"id": None, "fala": "O terminal ainda não tem dados."}
        try:
            if args.comando == "status":
                return investigacoes.status(c, args.investigacao_id)
            if args.comando == "consultar":
                return investigacoes.consultar(c, args.investigacao_id)
            if args.comando == "listar":
                return investigacoes.recentes(c, args.limite)
            return investigacoes.resumo_para_voz(c, args.investigacao_id, args.desde)
        except sqlite3.OperationalError:
            if args.comando == "listar":
                return []
            if args.comando == "status":
                return _sem_investigacao(args.investigacao_id)
            if args.comando == "consultar":
                st = _sem_investigacao(args.investigacao_id)
                return {"id": args.investigacao_id, "estado": None, "status": st, "resultado": None,
                        "fala": st["fala"] + " Resultado ainda não disponível.",
                        "nao_e_recomendacao": NAO_E_RECOMENDACAO}
            if args.investigacao_id is not None:
                return {"id": args.investigacao_id, "fala": f"Não encontrei a investigação {args.investigacao_id}."}
            return {"id": None, "fala": "O terminal ainda não tem dados."}


def _eh_leitura_entrega2(args) -> bool:
    if args.grupo in {"custos", "descobrir"}:
        return True
    if args.grupo == "universo" and args.comando == "contagem":
        return True
    return args.grupo == "investigacao" and args.comando in {"status", "consultar", "listar", "voz"}


def _executar_entrega2(args):
    if _eh_leitura_entrega2(args):
        return _executar_entrega2_leitura(args)
    from . import fila, investigacoes

    with ExitStack() as recursos:
        c = banco.conectar()
        recursos.callback(c.close)
        if args.grupo in {"carga", "universo"}:
            try:
                cp = pesquisa.conectar()
            except (sqlite3.Error, OSError):
                cp = None  # o terminal ainda pode registrar o erro por etapa
            if cp is not None:
                recursos.callback(cp.close)
            if args.grupo == "carga":
                r = carga.executar(c, cp, ano_fca=args.ano_fca, ano_receita_eua=args.ano_receita_eua,
                                   limite_sic=args.limite_sic, pasta=args.sementes)
            elif args.comando == "sic":
                r = carga.executar(c, cp, tipo="universo", etapas=("SIC",), limite_sic=args.limite)
            else:
                paises = tuple(p for p, ativo in (("BR", args.br or not args.eua),
                                                  ("US", args.eua or not args.br)) if ativo)
                r = carga.executar(c, cp, tipo="universo", etapas=paises,
                                   ano_fca=args.ano_fca, ano_receita_eua=args.ano_receita_eua)
            # Mantém as chaves principais das subrotinas manuais; a rotina
            # completa usa o resultado uniforme por etapa.
            legado = {}
            if args.grupo == "universo":
                legado = r["etapas"] if args.comando == "carregar" else {
                    "preenchidos": r["etapas"]["SIC"].get("preenchidos", 0)}
            return r | legado | {"contagem": carga.situacao(c)}
        cf = fila.abrir()
        recursos.callback(cf.close)
        if args.grupo == "investigacao":
            return investigacoes.cancelar(cf, c, args.investigacao_id, "cli")
        cp = investigacoes._abrir_pesquisa()
        if cp is not None:
            recursos.callback(cp.close)
        dados = investigacoes._dados(getattr(args, "data", None))
        recursos.callback(investigacoes._fechar_dados, dados)
        if args.grupo == "investigar":
            r = investigacoes.iniciar(cf, c, cp, args.pergunta, args.universo, args.profundidade, "cli", "cli",
                                      args.limite, dados=dados, em=args.data)
            if args.agora and r.get("estado") == "pedida":
                investigacoes.trabalhar(1, cf=cf, c=c, cp=cp, dados=dados, em=args.data)
                r = investigacoes.consultar(c, r["id"])
            return r
        feitos = investigacoes.trabalhar(args.limite, cf=cf, c=c, cp=cp, dados=dados)
        return {"processadas": feitos, "estados": {i: investigacoes.estado_atual(c, i) for i in feitos}}


GRUPOS_ENTREGA2 = {"carga", "universo", "descobrir", "investigar", "trabalhar", "custos", "investigacao"}


def _executar(args):
    if args.grupo in GRUPOS_ENTREGA2:
        return _executar_entrega2(args)
    with ExitStack() as recursos:
        if args.comando in {"importar", "rascunho", "checar"}:
            c = banco.conectar()
        else:
            c = banco.abrir_leitura()
            if c is None:
                raise ValueError("o terminal ainda não tem dados")
        recursos.callback(c.close)
        if args.comando == "importar":
            cp = pesquisa.conectar()
            recursos.callback(cp.close)
            return importar_arquivo(c, cp, args.arquivo, offline=args.offline)
        if args.comando == "no":
            return {"no": cadeias.obter_no(c, args.no_id),
                    "vizinhos": cadeias.vizinhos(c, args.no_id, args.data)}
        if args.comando == "caminho":
            return cadeias.caminho(c, args.origem, args.destino, args.data)
        if args.comando == "gargalos":
            return cadeias.gargalos(c, args.data, tema_id=args.tema_id)
        if args.comando == "expostas":
            return cadeias.empresas_expostas(c, args.tema_id, args.data)
        if args.comando == "ver":
            return explorador.explorar(c, args.tema_id, args.data, args.desde)
        if args.comando == "rascunho":
            co = oficina.abrir()
            recursos.callback(co.close)
            return {"tese_id": explorador.rascunho_tese_guiada(c, co, args.tema_id, args.ticker, "cli")}
        if args.registrar_rodada:
            return carga.executar(c, tipo="falsificadores", etapas=("falsificadores",), sujeito=args.sujeito)
        return falsificadores.checar(c, sujeito=args.sujeito)


def _imprimir_tema(resposta):
    print(resposta["fala"])
    print(f"Hash {resposta['hash']}")
    for fato in resposta["fatos"]:
        texto = " ".join(fato["texto"].split())
        texto = "".join(c if c.isprintable() else " " for c in texto)
        print(f"Fato publicado [{', '.join(fato['evidencias'])}] {texto}")
    for ev in resposta["evidencias"]:
        print(f"{ev['id']} | {ev['publicado_em']} | {ev['localizador']} | {ev['conteudo_sha256']} | {ev['url']}")
    for empresa in resposta["empresas"]:
        print(f"Empresa {empresa['nome']} ({', '.join(empresa['tickers']) or empresa['pais'] or 'sem ticker'})"
              f" | {empresa['saltos']} salto(s) | confiança {empresa['confianca']}")
    for afirmacao in resposta["inferencias"]:
        print(f"Inferência: {afirmacao['texto']}")
    for lacuna in resposta["lacunas"]:
        print(f"Lacuna: {lacuna['pergunta']}")
    for condicao in resposta["falsificadores"]:
        print(f"Falsificador: {condicao['descricao']} | checar até {condicao['checar_ate']}")


def _imprimir_descoberta(r):
    res = r.get("resultado") or r
    if res is None or "filtro_aplicado" not in res:
        print(r.get("fala", ""))
        return
    print(f"Filtro aplicado: {res['filtro_aplicado']}")
    for x in res["candidatos"]:
        motivos = "; ".join(m["detalhe"] for m in x["motivos"])
        rotulo_porte = x.get("porte") or "?"
        if x.get("porte_tipo") == "descritivo" or (x["pais"] == "US" and x.get("porte")):
            rotulo_porte += " (descritivo; não point-in-time)"
        print(f"- {x['ticker']:<7} {x['nome'][:40]:<40} {x['pais']} {x.get('setor') or '-':<15} "
              f"{rotulo_porte:<8} {x['pontos']:>3} pts | {motivos}")
        for l in x["lacunas"]:
            print(f"    lacuna: {l}")
    for e in res.get("excluidos", []):
        print(f"  excluída {e['ticker']}: {e['motivo']}")
    for f in res.get("fora_do_universo", []):
        print(f"  fora do universo: {f['nome']} ({f['motivo']})")
    if "fala" in r:
        print(r["fala"])
    if "etapas" in r:
        for e in r["etapas"]:
            print(f"  etapa {e['agente']:<16} {e['modo']:<14} {e['latencia_ms']:>6} ms  modelo={e['modelo']} "
                  f"custo=US$ {e['custo_lista_usd']:.2f}")
    print(res.get("nao_e_recomendacao", "Lista para estudo, não recomendação de compra ou venda."))


def main():
    parser = _parser()
    args = parser.parse_args()
    if args.grupo == "documentos":
        return _documentos_main(args)
    if args.grupo == "trabalhar":
        try:
            with execucoes.registrar("terminal") as registro:
                resposta = _executar(args)
                estados = list(resposta["estados"].values())
                falhas = sum(e not in ("concluida", "cancelada", "aguardando_dados") for e in estados)
                if estados and falhas == len(estados):
                    registro.status = "falhou"
                elif falhas or "aguardando_dados" in estados:
                    registro.status = "parcial"
                else:
                    # Fila vazia é uma rodada bem-sucedida do trabalhador.
                    registro.status = "ok"
            resposta["status"] = registro.status
        except Exception:
            print(json.dumps({"status": "falhou", "erro": "Não foi possível processar a fila."}))
            return 1
        print(json.dumps(resposta, indent=2, ensure_ascii=False))
        return 1 if registro.status == "falhou" else 0
    if args.grupo == "carga" or (args.grupo == "falsificadores" and args.registrar_rodada):
        try:
            resposta = _executar(args)
        except (sqlite3.Error, OSError):
            print(json.dumps({"status": "erro", "motivo": "Não foi possível abrir ou registrar a rodada no terminal."}))
            return 1
    else:
        try:
            resposta = _executar(args)
        except (OSError, ValueError, KeyError) as exc:
            parser.exit(1, f"investir-terminal: {exc}\n")
    if args.grupo in {"descobrir", "investigar"} and not (args.json_global or args.json):
        _imprimir_descoberta(resposta)
    elif getattr(args, "comando", None) == "ver" and not (args.json_global or args.json):
        _imprimir_tema(resposta)
    else:
        print(json.dumps(resposta, indent=2, ensure_ascii=False))
    if getattr(args, "comando", None) == "importar" and resposta["erros"]:
        raise SystemExit(1)
    if args.grupo in {"carga", "universo", "falsificadores"} and isinstance(resposta, dict) and resposta.get("status") in ("erro", "bloqueada"):
        return 1
