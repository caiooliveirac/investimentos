"""Verificação manual offline do auditor, inclusive com WAL ativo."""
import json
import os
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from investir.radar import base
from investir.store import Store
from investir.terminal import banco, fila
from investir.teses import oficina
from investir.teses.modelo import TeseGuiada

script = Path(__file__).with_name("auditoria-producao.sh").resolve()
secret = "AUDITORIA_SENTINELA_NAO_ECOAR"

with tempfile.TemporaryDirectory() as directory:
    home = Path(directory)
    with patch.dict(os.environ, {"INVESTIR_HOME": directory, "INVESTIR_LLM": secret}):
        radar = base.abrir()
        teses = oficina.abrir()
        terminal = banco.conectar()
        queue = fila.abrir()
        memory = Store(home / "investir.sqlite")
        (home / "radar.json").write_text(json.dumps({"feeds": [], secret: secret}))
        statement = """
            INSERT INTO itens(chave,tipo,fonte,titulo,url,data_evento,coletado_em)
            VALUES (?, 'carta','Dynamo',?,?,'2024-11-02','2024-11-03')
        """
        url = "https://example.org/public.pdf?token=" + secret
        radar.executemany(statement, [("a", secret, url), ("b", secret, url), ("c", secret, "inválido")])
        radar.execute("INSERT INTO coletas(ts,fonte,status,detalhe) VALUES (?,?,?,?)",
                      ("2024-11-03", "feed:Dynamo", "erro", secret))
        radar.commit()
        tese = TeseGuiada(ticker="VULC3", titulo="Teste de auditoria", gestora="Guepardo",
                          resumo="Resumo suficiente para o teste de auditoria", horizonte_meses=12)
        oficina.criar(teses, tese, secret)
        memory.append("tese", {"gestora": "Encore", "tese": secret})
        first = fila.pedir(queue, "Pedido para cancelar", {}, "cli", secret)
        fila.cancelar(queue, first, secret)
        second = fila.pedir(queue, "Pedido concluído", {}, "cli", secret)
        fila.pedir(queue, "Pedido sem execução", {}, "cli", secret)
        terminal.execute("INSERT INTO investigacoes VALUES (?,?,?,?,?,?)",
                         (second, "hash", secret, "{}", "2024-11-03", "teste"))
        terminal.execute("INSERT INTO investigacoes_estados(investigacao,ts,estado) VALUES (?,?,?)",
                         (second, "2024-11-03", "concluida"))
        terminal.commit()

        def snapshot():
            return {p.relative_to(home): (p.read_bytes(), p.stat().st_mtime_ns)
                    for p in home.rglob("*") if p.is_file()}

        def audit():
            before = snapshot()
            result = subprocess.run([str(script), "--checkout", str(Path.cwd())],
                                    capture_output=True, text=True, check=True)
            assert before == snapshot(), "Arquivo criado/removido ou alterado"
            assert secret not in result.stdout + result.stderr
            assert not result.stderr
            assert "consulta indisponível" not in result.stdout, result.stdout
            for expected in ('"grupos_url":1', '"gestora":"Guepardo"', '"gestora":"Encore"',
                             'fila pendentes pelo critério do app 1', "URL inválida",
                             'INVESTIR_LLM=set', '"status":"erro"'):
                assert expected in result.stdout, result.stdout
            return result.stdout

        assert (home / "radar/radar.sqlite-wal").stat().st_size > 0
        live = audit()
        for db in (radar, teses, terminal, queue):
            db.close()
        assert not (home / "radar/radar.sqlite-wal").exists()
        clean = audit()
        assert live == clean
        print("OK: WAL ativo e bancos fechados, saídas iguais, bytes e mtimes intactos, sentinelas ausentes")
        print(clean)
