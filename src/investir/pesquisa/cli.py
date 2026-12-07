"""CLI da pesquisa: investir-pesquisa {ingerir,ingerir-sec,dossie,debate,falsificadores,exportar,taxa-base}.

Exemplos:
  investir-pesquisa ingerir WEGE3 MSFT        # baixa CVM/SEC e grava fatos
  investir-pesquisa ingerir-sec --limite 5    # atende pedidos SEC da fila (lida em modo somente leitura)
  investir-pesquisa taxa-base                 # corte transversal CVM (receita/EBIT de todas)
  investir-pesquisa dossie WEGE3              # monta e guarda o pacote congelado
  investir-pesquisa debate WEGE3              # Claude × Codex sobre o último pacote, com árbitro
  investir-pesquisa falsificadores            # avalia falsificadores das teses v2 contra fatos novos
  investir-pesquisa exportar WEGE3 --para ../investing/dossies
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
from . import banco, cvm, debate, dossie, exportar, sec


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
    args = ap.parse_args(argv)
    if args.cmd == "semanal":
        return _semanal()
    if args.cmd == "ingerir-sec":
        return _ingerir_sec(args.limite)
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
