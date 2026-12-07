"""Demonstração offline (fixtures sintéticas): pacote BR e EUA, reprodução após mutação do banco."""
import json, os, sys, tempfile
from pathlib import Path
sys.path.insert(0, "tests")
d = Path(tempfile.mkdtemp()); os.environ["INVESTIR_HOME"] = str(d); os.environ.pop("INVESTIR_YAHOO_AUTORIZADO", None)
import httpx
httpx.Client = lambda *a, **k: (_ for _ in ()).throw(AssertionError("rede"))
from investir.pesquisa import banco, dossie
import fixtures_dossie as FX
c = banco.conectar(); w = FX.mundo(c, d)
for t in ("FICT3", "FICU", "BANC3", "FIIX11", "FBNK", "REIX"):
    emp = dossie.resolver_empresa(c, t, mercado_sqlite=w["mercado"], terminal_sqlite=w["terminal"])
    p = dossie.montar(c, emp, FX.EM, w["mercado"])
    linha = {"ticker": t, "emissor": emp.emissor, "pais": emp.pais, "moeda": emp.moeda, "industria": emp.industria_damodaran,
             "aplicavel": p["aplicabilidade"]["aplicavel"], "motivo": p["aplicabilidade"]["motivo"], "hash": p["hash"][:16]}
    if p["dcf_base"]:
        rev = p["reverso"]["crescimento_5a"]
        linha |= {"preco": p["preco"]["valor"], "preco_fonte": p["preco"]["fonte"], "valor_por_acao": round(p["dcf_base"]["por_acao"], 4),
                  "crescimento_exigido_5a": [round(x, 6) for x in rev["raizes"]], "diagnostico": rev["diagnostico"],
                  "limitacoes_point_in_time": p["point_in_time"]["limitacoes"]}
        antes = p["hash"]
        c.execute("UPDATE fatos SET valor = valor * 2 WHERE emissor=?", (emp.emissor,)); c.commit()
        r = dossie.reproduzir(json.loads(json.dumps(p)))
        linha["reproduzido_apos_mutacao_do_banco"] = (r["hash"] == antes and r["dcf_base"] == p["dcf_base"] and r["reverso"] == p["reverso"])
        linha["remontado_com_banco_mutado_hash_diferente"] = dossie.montar(c, emp, FX.EM, w["mercado"])["hash"] != antes
    print(json.dumps(linha, ensure_ascii=False))
