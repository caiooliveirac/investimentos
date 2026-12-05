"""Benchmark repetível; somente dados artificiais, sem rede nem serviços reais."""
import cProfile
import inspect
import os
import pstats
import statistics
import tempfile
import time
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from starlette.testclient import TestClient

from investir.mercado import base
from investir.analise.adaptador import SCHEMA_PONTUACAO
from investir.store import Store
from investir.web.app import create_app


def preparar(home: Path):
    os.environ["INVESTIR_HOME"] = str(home)
    tickers = [f"FIC{i:04d}" for i in range(500)]
    dias = [date.today() - timedelta(days=i) for i in reversed(range(5 * 365))]
    dias = [d.isoformat() for d in dias if d.weekday() < 5]
    with closing(base.abrir()) as c, c:
        c.executescript(SCHEMA_PONTUACAO)
        c.executemany("INSERT INTO ativos(ticker,classe,atualizado_em) VALUES (?, 'acao', ?)",
                      ((t, dias[-1]) for t in tickers))
        c.executemany("INSERT INTO precos(ticker,data,fechamento) VALUES (?,?,42)",
                      ((t, d) for t in tickers for d in dias))
        c.executemany("INSERT INTO tecnico(ticker,data,fechamento,pregoes) VALUES (?,?,42,250)",
                      ((t, d) for t in tickers for d in dias[-500:]))
        c.executemany("INSERT INTO fundamentos(data,ticker,fonte,payload) VALUES (?,?,'fundamentus',?)",
                      ((d, t, '{"pl":12,"roic":0.1}') for d in dias[-500:] for t in tickers))
        c.executemany("INSERT INTO pontuacao(data,ticker,metodologia_versao,total,justificativa) VALUES (?,?,'demo',0.5,?)",
                      ((d, t, '{"coletas":{}}') for d in dias[-500:] for t in tickers))
        c.executemany("INSERT INTO coletas(ts,fonte,status,detalhe) VALUES (?,?,'ok','{}')",
                      ((d + "T12:00:00+00:00", f) for d in dias for f in
                       ("mercado", "tecnico", "cotahist", "fundamentus-acoes", "fundamentus-fiis", "pontuacao")))
        print("Linhas:", {t: c.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                          for t in ("ativos", "precos", "tecnico", "fundamentos", "pontuacao", "coletas")})
    with Store(home / "investir.sqlite") as s:
        # Somente para gerar a fixture descartável mais depressa. A Home
        # medida abre outro handle em modo ro; não altera journal nem timeout.
        s.conn.execute("PRAGMA synchronous=OFF")
        for i in range(10000):
            s.append("resultado", {"artificial": i, "texto": "x" * 1000})
    print("Memória: 10000 eventos; payload aproximado 1 KiB.")


def medir():
    import sqlite3
    from investir import saude
    from investir.web import dados

    print("SQLite:", sqlite3.sqlite_version, "Python:", os.sys.version.split()[0])
    print("Código:", Path(dados.__file__).relative_to(Path(dados.__file__).parents[3]))
    with tempfile.TemporaryDirectory(prefix="investir-benchmark-") as pasta:
        preparar(Path(pasta))
        with TestClient(create_app(require_auth=False)) as client:
            assert client.get("/").status_code == 200
            amostras = []
            for _ in range(9):
                inicio = time.perf_counter()
                r = client.get("/")
                amostras.append((time.perf_counter() - inicio) * 1000)
                assert r.status_code == 200
            print("Home GET (ms):", [round(x, 2) for x in amostras])
            print("Mediana (ms):", round(statistics.median(amostras), 2), "máx:", round(max(amostras), 2))
        # Perfil no mesmo thread para capturar as consultas, não a espera do TestClient.
        p = cProfile.Profile()
        p.enable()
        if "memoria" in inspect.signature(saude.resumo).parameters:
            r = dados.resumo()
            saude.resumo(memoria=r)
        else:
            saude.resumo()
            dados.resumo()
        p.disable()
        pstats.Stats(p).sort_stats("cumulative").print_stats(30)


if __name__ == "__main__":
    medir()
