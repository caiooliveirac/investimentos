"""CLI da pesquisa: investir-pesquisa {ingerir,ingerir-sec,dossie,debate,falsificadores,exportar,taxa-base,documentos}.

Exemplos:
  investir-pesquisa ingerir WEGE3 MSFT        # baixa CVM/SEC e grava fatos
  investir-pesquisa ingerir-sec --limite 5    # atende pedidos SEC da fila (lida em modo somente leitura)
  investir-pesquisa taxa-base                 # corte transversal CVM (receita/EBIT de todas)
  investir-pesquisa dossie WEGE3              # monta e guarda o pacote congelado
  investir-pesquisa debate WEGE3              # Claude × Codex sobre o último pacote, com árbitro
  investir-pesquisa falsificadores            # avalia falsificadores das teses v2 contra fatos novos
  investir-pesquisa exportar WEGE3 --para ../investing/dossies
  investir-pesquisa documentos registrar --emissor cvm:5410 --documento DFP-2025 --tipo DFP \\
      --arquivo ./dfp.txt --url https://exemplo --publicado-em 2026-03-15 --periodo-fim 2025-12-31 --periodo-tipo anual
  investir-pesquisa documentos versoes WEGE3 --json
  investir-pesquisa documentos diff WEGE3 --documento DFP-2025 --json
"""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import closing
from datetime import date
from pathlib import Path

from .. import config, execucoes
from ..store import Store
from . import banco, consulta_documentos as cdocs, cvm, debate, documentos, dossie, exportar, sec


def _dir(ticker: str) -> Path:
    p = banco.raiz() / "dossies" / ticker
    p.mkdir(parents=True, exist_ok=True)
    return p


def ultimo(ticker: str, tipo: str = "pacote") -> tuple[Path, dict]:
    arqs = sorted(_dir(ticker).glob(f"*-{tipo}.json"))
    if not arqs:
        raise SystemExit(f"nenhum {tipo} de {ticker}; rode `investir-pesquisa dossie {ticker}`")
    return arqs[-1], json.loads(arqs[-1].read_text())


def _bases_locais() -> dict[str, Path | None]:
    """mercado.sqlite e terminal.sqlite do $INVESTIR_HOME, só quando já existem (nunca cria)."""
    h = config.home(criar=False)
    m, t = h / "mercado.sqlite", h / "terminal" / "terminal.sqlite"
    return {"mercado_sqlite": m if m.is_file() else None, "terminal_sqlite": t if t.is_file() else None}


def _empresa(c, t: str, *, em: date | None = None) -> dossie.Empresa:
    """Emissor BR/EUA pelo cadastro local (pesquisa, mercado, terminal, CVM em cache); pilotos são só curadoria."""
    try:
        return dossie.resolver_empresa(c, t, **_bases_locais(), em=em)
    except (dossie.EmpresaNaoEncontrada, dossie.EmpresaAmbigua, ValueError) as e:
        raise SystemExit(f"{t}: {e}") from None


def _conviccao(c, meses: int) -> dict:
    from ..radar.coletor import carregar_config
    from ..radar.cda_revalidacao import Politica
    from . import conviccao
    cfg = carregar_config()
    r = conviccao.backfill(c, cfg.get("gestoras", []), meses=meses, politica=Politica.de_config(cfg))
    print(json.dumps({**r, "novos": list(r["novos"])}, ensure_ascii=False))
    return r


def _triagem(c, hoje: date, *, ingerir: bool, limite: int | None = None, sem_radar: bool = False) -> dict:
    from . import conviccao, triagem
    if ingerir:
        print(json.dumps(cvm.ingerir_todas(c, range(2014, hoje.year), range(hoje.year - 1, hoje.year + 1))))
    merc = config.home() / "mercado.sqlite"
    res = triagem.rodar(c, merc, hoje, limite, guardar_pacotes=banco.raiz() / "dossies")
    triagem.juntar_conviccao(res, conviccao.medir(c, merc))
    d = banco.raiz() / "triagem"
    d.mkdir(exist_ok=True)
    f = d / f"{hoje.isoformat()}.json"
    f.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str))
    dest = triagem.destaques(res)
    if not sem_radar:
        from ..radar import base as rbase
        with closing(rbase.abrir()) as rc:
            n = triagem.gravar_radar(rc, res)
            rbase.registrar_coleta(rc, "triagem", "ok", f"{len(res['linhas'])} empresas, {n} itens novos")
        print(f"radar: {n} itens novos")
    print(f"{len(res['linhas'])} empresas, {len(res['falhas'])} falhas, {len(dest)} destaques -> {f}")
    for l in dest[:15]:
        e = l["expectativa"]
        print(f"  {l['ticker']:6} q={l['nota_qualidade']:.2f} TIR={e['retorno_implicito'] or 0:.1%} "
              f"WACC={l['wacc']:.1%} conv={(l.get('conviccao') or {}).get('n_convictas', 0)} {l['quadrante']}")
    return res


def _semanal() -> int:
    """A rodada agendada prova CDA + ingestão CVM + triagem, nessa ordem."""
    interrompida = False
    try:
        with execucoes.registrar("pesquisa") as registro:
            try:
                with closing(banco.conectar()) as c:
                    conv = _conviccao(c, 24)
                    # Uma falha na triagem não apaga a coleta aproveitável de CDA.
                    tem_cda = bool(conv["completos"])
                    registro.status = "parcial" if tem_cda else "falhou"
                    res = _triagem(c, date.today(), ingerir=True)
                    tem_triagem = bool(res["linhas"])
                    if tem_cda and tem_triagem and not res["falhas"]:
                        registro.status = "ok"
                    elif tem_cda or tem_triagem:
                        registro.status = "parcial"
                    else:
                        registro.status = "falhou"
            except Exception:
                interrompida = True
                if registro.status == "ok":
                    registro.status = "falhou"
        status = registro.status
    except Exception:
        status, interrompida = "falhou", True
    out = {"status": status}
    if interrompida:
        out["erro"] = "Rodada semanal interrompida."
    print(json.dumps(out))
    return 1 if interrompida or status == "falhou" else 0


def _limite_positivo(v: str) -> int:
    try:
        n = int(v)
    except ValueError:
        raise argparse.ArgumentTypeError("informe um inteiro positivo") from None
    if n < 1:
        raise argparse.ArgumentTypeError("informe um inteiro positivo")
    return n


def _dumps(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, default=str)


def _emitir(payload: dict, como_json: bool, texto: str) -> None:
    print(_dumps(payload) if como_json else texto)


def _falha_doc(mensagem: str, *, como_json: bool = True) -> int:
    payload = cdocs.erro_diff(mensagem)
    _emitir(payload, como_json, mensagem)
    return 1


def _emissor_da_pesquisa(ident: str, c, *, em: date | None = None) -> str:
    """`cvm:`/`sec:` direto, ou ticker resolvido por `_empresa` (cadastro local)."""
    bruto = ident.strip()
    if bruto.lower().startswith(("cvm:", "sec:")):
        return documentos.validar_emissor(bruto)[0]
    return _empresa(c, bruto, em=em).emissor


def _identificador_doc(args) -> str:
    posicional = getattr(args, "emissor_ou_ticker", None)
    explicito = getattr(args, "emissor", None)
    if explicito and posicional and explicito.strip() != posicional.strip():
        raise ValueError("informe o emissor em --emissor ou o ticker posicional, não os dois diferentes")
    ident = (explicito or posicional or "").strip()
    if not ident:
        raise ValueError("informe --emissor ou o ticker")
    return ident


def _documentos(args) -> int:
    """Registrar grava só em pesquisa/. Versões e diff leem com abrir_leitura()."""
    try:
        if args.doc_cmd == "registrar":
            return _documentos_registrar(args)
        if args.doc_cmd == "versoes":
            return _documentos_versoes(args)
        return _documentos_diff(args)
    except SystemExit as exc:
        if isinstance(exc.code, int):
            raise
        return _falha_doc(str(exc.code or "emissor não encontrado"), como_json=getattr(args, "json", True))
    except ValueError as exc:
        return _falha_doc(str(exc), como_json=getattr(args, "json", True))


def _documentos_registrar(args) -> int:
    ident = _identificador_doc(args)
    caminho = Path(args.arquivo)
    if not caminho.is_file():
        return _falha_doc(f"arquivo não encontrado: {caminho}")
    try:
        conteudo = caminho.read_bytes()
    except OSError as exc:
        return _falha_doc(f"não foi possível ler o arquivo ({exc.strerror or 'erro de leitura'})")
    c = banco.conectar()
    try:
        emissor = _emissor_da_pesquisa(ident, c)
        versao = documentos.registrar_versao(
            c,
            emissor=emissor,
            documento=args.documento,
            documento_tipo=args.tipo,
            conteudo=conteudo,
            url=args.url,
            publicado_em=args.publicado_em,
            periodo_fim=args.periodo_fim,
            periodo_tipo=args.periodo_tipo,
            periodo_inicio=args.periodo_inicio,
            versao_fonte=args.versao_fonte or "",
            titulo=args.titulo or "",
        )
    finally:
        c.close()
    print(_dumps({
        "id": versao.id,
        "versao": versao.versao,
        "artefato_sha256": versao.artefato_sha256,
        "publicado_em": versao.publicado_em,
        "secoes_count": versao.secoes_count,
    }))
    return 0


def _documentos_versoes(args) -> int:
    ate = cdocs.validar_data(args.ate, "--ate")
    c = banco.abrir_leitura()
    try:
        if c is None:
            payload = cdocs.base_ausente_lista(args.documento, ate)
        else:
            emissor = _emissor_da_pesquisa(args.emissor_ou_ticker, c, em=ate)
            payload = cdocs.listar_consulta(c, emissor, documento=args.documento, ate=ate)
    finally:
        if c is not None:
            c.close()
    _emitir(payload, args.json, cdocs.texto_versoes(payload))
    return 0


def _documentos_diff(args) -> int:
    em = cdocs.validar_data(args.em, "--em")
    c = banco.abrir_leitura()
    try:
        if c is None:
            payload = cdocs.base_ausente_diff()
        else:
            emissor = _emissor_da_pesquisa(args.emissor_ou_ticker, c, em=em)
            payload = cdocs.diff_consulta(
                c,
                emissor,
                documento=args.documento,
                anterior=args.anterior,
                atual=args.atual,
                max_secoes=args.max_secoes,
                em=em,
            )
    finally:
        if c is not None:
            c.close()
    _emitir(payload, args.json, cdocs.texto_diff(payload))
    return cdocs.codigo_diff(payload)


def _ingerir_sec(limite: int) -> int:
    """Rodada do trabalhador SEC: JSON seguro na saída; 1 só quando nada pôde ser feito."""
    from . import ingestao_sec
    try:
        r = ingestao_sec.processar_fila(limite=limite)
    except Exception:
        r = {"status": "falhou", "erro": "Rodada de ingestão SEC interrompida."}
    print(ingestao_sec.resumo_json(r))
    return 0 if r["status"] in ("ok", "parcial", "sem_pendencias") else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="investir-pesquisa")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("semanal", help="rotina agendada: convicção, CVM e triagem")
    a = sub.add_parser("ingerir"); a.add_argument("tickers", nargs="+")
    a = sub.add_parser("ingerir-sec", help="atende a fila de pedidos de ingestão SEC (escreve só em pesquisa/)")
    a.add_argument("--limite", type=_limite_positivo, default=5)
    sub.add_parser("taxa-base")
    a = sub.add_parser("dossie"); a.add_argument("tickers", nargs="+"); a.add_argument("--data")
    a = sub.add_parser("debate"); a.add_argument("ticker")
    a.add_argument("--proponente", default="claude"); a.add_argument("--cetico", default="codex")
    sub.add_parser("falsificadores")
    a = sub.add_parser("conviccao", help="baixa/atualiza 24 meses de carteiras CDA das gestoras do radar")
    a.add_argument("--meses", type=int, default=24)
    a = sub.add_parser("triagem", help="mercado inteiro: qualidade × retorno implícito × convicção; grava no radar")
    a.add_argument("--limite", type=int); a.add_argument("--sem-radar", action="store_true")
    a.add_argument("--ingerir", action="store_true", help="reingere DFP/ITR de todas as companhias antes")
    a = sub.add_parser("exportar"); a.add_argument("tickers", nargs="+"); a.add_argument("--para", required=True)
    docs = sub.add_parser("documentos", help="versões e diff determinístico de documentos oficiais CVM/SEC")
    dsub = docs.add_subparsers(dest="doc_cmd", required=True)
    reg = dsub.add_parser("registrar", help="grava uma versão imutável em pesquisa/ e imprime o JSON")
    reg.add_argument("emissor_ou_ticker", nargs="?")
    reg.add_argument("--emissor", help="id cvm: ou sec:; se omitido, o positional é um ticker")
    reg.add_argument("--documento", required=True)
    reg.add_argument("--tipo", required=True, help="DFP, ITR, FRE, IPE ou formulário SEC")
    reg.add_argument("--arquivo", required=True, help="PDF, HTML ou TXT local; nada é baixado")
    reg.add_argument("--url", required=True)
    reg.add_argument("--publicado-em", required=True)
    reg.add_argument("--periodo-fim", required=True)
    reg.add_argument("--periodo-tipo", required=True)
    reg.add_argument("--periodo-inicio")
    reg.add_argument("--versao-fonte", default="")
    reg.add_argument("--titulo", default="")
    ver = dsub.add_parser("versoes", help="lista versões já gravadas (não cria a base)")
    ver.add_argument("emissor_ou_ticker")
    ver.add_argument("--documento")
    ver.add_argument("--ate", help="só publicações até esta data YYYY-MM-DD")
    ver.add_argument("--json", action="store_true")
    dif = dsub.add_parser("diff", help="diff determinístico entre duas versões (não cria a base)")
    dif.add_argument("emissor_ou_ticker")
    dif.add_argument("--anterior", help="id da versão ou número (v1, 1)")
    dif.add_argument("--atual")
    dif.add_argument("--documento")
    dif.add_argument("--max-secoes", type=int, default=None)
    dif.add_argument("--em", help="corte de publicação e data-base da comparação de guidance")
    dif.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "semanal":
        return _semanal()
    if args.cmd == "ingerir-sec":
        return _ingerir_sec(args.limite)
    if args.cmd == "documentos":
        return _documentos(args)
    c = banco.conectar()
    hoje = date.today()

    if args.cmd == "ingerir":
        for t in args.tickers:
            e = _empresa(c, t)
            if not e.emissor.startswith(("cvm:", "sec:")):
                print(t, json.dumps({"erro": f"{e.emissor} não é companhia CVM/SEC: nada a ingerir"}, ensure_ascii=False))
                continue
            if e.emissor.startswith("cvm:"):
                r = cvm.ingerir(c, {e.emissor[4:]}, range(2014, hoje.year), range(hoje.year - 2, hoje.year + 1))
            else:
                r = sec.ingerir(c, e.emissor[4:])
            print(t, json.dumps(r, ensure_ascii=False))
    elif args.cmd == "taxa-base":
        print(json.dumps(cvm.ingerir_corte(c, range(2014, hoje.year)), ensure_ascii=False))
    elif args.cmd == "dossie":
        em = date.fromisoformat(args.data) if args.data else hoje
        rc = 0
        for t in args.tickers:
            emp = _empresa(c, t, em=em)
            try:
                p = dossie.montar(c, emp, em, _bases_locais()["mercado_sqlite"])
            except (dossie.InsumosInsuficientes, dossie.MoedaIncompativel) as e:
                print(f"{t}: sem pacote — {e}")
                rc = 1
                continue
            f = dossie.salvar_pacote(p)
            if (p.get("aplicabilidade") or {}).get("aplicavel") is False:
                print(f"{t}: FCFF não aplicável ({p['aplicabilidade']['motivo']}); pacote de diagnóstico sem DCF · {f}")
                continue
            d = p["dcf_base"]
            print(f"{t}: preço {p['preco']['valor']:.2f} {p['preco']['moeda']} · caso-base {d['por_acao']:.2f} · "
                  f"crescimento implícito {[round(x, 4) for x in p['reverso']['crescimento_5a']['raizes']]} · {f}")
        return rc
    elif args.cmd == "debate":
        _, p = ultimo(args.ticker)
        if dossie.hash_pacote(p) != p["hash"]:
            raise SystemExit("pacote alterado depois de congelado (hash não confere)")
        store = Store(config.db_path())
        r = debate.rodar(p, store, {"proponente": args.proponente, "cetico": args.cetico})
        f = _dir(args.ticker) / f"{p['data_base']}-{p['hash'][:12]}-debate.json"
        f.write_text(json.dumps(r, ensure_ascii=False, indent=1, default=str))
        for papel in r["rodada1"]:
            v = r["arbitro"][papel]["valuation_do_motor"] or {}
            print(f"{papel}: {r['rodada1'][papel]['veredito']} -> {r['rodada2'][papel]['veredito_final']} · "
                  f"árbitro {r['arbitro'][papel]['contagem']} · motor {v.get('por_acao')}")
        print("custo", json.dumps(r["custo"]["custo_lista_total_usd"]), "·", f)
    elif args.cmd == "conviccao":
        _conviccao(c, args.meses)
    elif args.cmd == "triagem":
        _triagem(c, hoje, ingerir=args.ingerir, limite=args.limite, sem_radar=args.sem_radar)
    elif args.cmd == "falsificadores":
        store = Store(config.db_path())
        for ev in store.todos("tese"):
            pl = ev["payload"]
            if pl.get("schema_version") != "2":
                continue
            tk = (pl.get("tickers") or [""])[0]
            try:
                emp = dossie.resolver_empresa(c, tk, **_bases_locais()) if tk else None
            except (dossie.EmpresaNaoEncontrada, dossie.EmpresaAmbigua):
                emp = None
            if not emp or not emp.emissor.startswith(("cvm:", "sec:")):
                continue
            for fz in pl.get("falsificadores") or []:
                r = dossie.avaliar_falsificador(c, emp.emissor, fz, hoje)
                print(ev["id"], emp.ticker, fz.get("id"), fz["metrica"], fz["operador"], fz["limiar"], "->", r["estado"])
    elif args.cmd == "exportar":
        for t in args.tickers:
            _, p = ultimo(t)
            try:
                _, d = ultimo(t, "debate")
                if d["hash_pacote"] != p["hash"]:
                    d = None
            except SystemExit:
                d = None
            destino = Path(args.para)
            destino.mkdir(parents=True, exist_ok=True)
            pub = exportar.publico(p, d)
            (destino / f"{t}.json").write_text(json.dumps(pub, ensure_ascii=False, indent=1, default=str))
            print(t, "->", destino / f"{t}.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
