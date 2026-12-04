"""Comandos locais de ingestão, consulta e oficina do terminal."""

import argparse
import gzip
import hashlib
import json
from contextlib import ExitStack
from datetime import date, datetime
from pathlib import Path

from ..pesquisa import artefatos, banco as pesquisa
from ..teses import oficina
from . import banco, cadeias, explorador, falsificadores
from .modelo import Semente


def _gravar_fixture(c, manifesto: Path):
    """Carrega bytes versionados e confere seu manifesto antes de persistir."""
    for gravacao in json.loads(manifesto.read_text()):
        caminho = manifesto.parent / gravacao["arquivo"]
        bruto = caminho.read_bytes()
        if caminho.suffix == ".gz":
            bruto = gzip.decompress(bruto)
        if hashlib.sha256(bruto).hexdigest() != gravacao["sha256"]:
            raise ValueError(f"gravação adulterada: {caminho.name}")
        fonte = gravacao["fonte"]
        termos = artefatos.TERMOS.get(fonte, "")
        if gravacao.get("nota"):
            termos = f"{termos} {gravacao['nota']}".strip()
        artefatos.registrar(
            c, gravacao["url"], fonte, bruto, gravacao.get("tipo", ""),
            coletado_em=datetime.fromisoformat(gravacao["coletado_em"]), termos=termos,
        )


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

    for cmd in consultas:
        cmd.add_argument("--data", type=date.fromisoformat)
    for cmd in [*consultas, importar, rascunho, checar]:
        cmd.add_argument("--json", action="store_true")
    return parser


def _executar(args):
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
            semente = Semente.model_validate_json(args.arquivo.read_text())
            if args.offline and semente.gravacoes:
                _gravar_fixture(cp, args.arquivo.parent / semente.gravacoes)
            return cadeias.importar_semente(c, semente, c_pesq=cp, offline=args.offline)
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


def main():
    parser = _parser()
    args = parser.parse_args()
    try:
        resposta = _executar(args)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"investir-terminal: {exc}\n")
    if args.comando == "ver" and not (args.json_global or args.json):
        _imprimir_tema(resposta)
    else:
        print(json.dumps(resposta, indent=2, ensure_ascii=False))
    if args.comando == "importar" and resposta["erros"]:
        raise SystemExit(1)
