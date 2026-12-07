"""Fila e trabalhador isolado de ingestão SEC sob demanda (issue #149), sem rede real."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from investir import sec_contato
from investir.pesquisa import artefatos, banco, ingestao_sec, sec
from investir.pesquisa import cli as pcli
from investir.terminal import fila

UA = "Pesquisa Fixture operador@invalid.test"
CIK_A = "0000000101"
CIK_B = "0000000202"
CIK_C = "0000000303"


def _companyfacts(nome: str) -> dict:
    bom = {"start": "2024-01-01", "end": "2024-12-31", "val": 1000, "accn": "0000000101-25-000001",
           "fy": 2024, "fp": "FY", "form": "10-K", "filed": "2025-02-01"}
    return {"entityName": nome, "facts": {
        "us-gaap": {
            "Revenues": {"units": {"USD": [
                bom,
                bom | {"filed": None},                       # sem filed
                bom | {"end": "2024-13-45"},                 # data inválida
                bom | {"accn": None},                        # sem accn
                bom | {"val": "1000"},                       # valor textual
                bom | {"val": float("nan")},                 # não finito
                bom | {"val": True},                         # booleano não é número
                "lixo",
            ]}},
            "NetIncomeLoss": {"units": {"USD": [bom | {"val": 100}]}},
        },
        "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
            {"end": "2025-01-20", "val": 50, "accn": "0000000101-25-000001", "form": "10-K", "filed": "2025-02-01"},
            {"end": "2025-01-20", "val": None, "accn": "x", "form": "10-K", "filed": "2025-02-01"},
        ]}}},
    }}


class Fonte:
    """EDGAR simulado: conta acessos, guarda o UA recebido e permite falhas por CIK."""

    def __init__(self, falhas: dict[str, int] | None = None, malformado: set[str] | None = None):
        self.falhas = falhas or {}
        self.malformado = malformado or set()
        self.hits: list[str] = []
        self.uas: set[str] = set()

    def responder(self, req: httpx.Request) -> httpx.Response:
        self.hits.append(str(req.url))
        self.uas.add(req.headers.get("User-Agent", ""))
        assert req.url.host == "data.sec.gov"
        nome = req.url.path.rsplit("/", 1)[-1]
        cik = nome.removeprefix("CIK").removesuffix(".json")
        if cik in self.falhas:
            return httpx.Response(self.falhas[cik], text=f"erro {UA}")
        if cik in self.malformado:
            return httpx.Response(200, content=b"[1, 2, 3]", headers={"content-type": "application/json"})
        if "/companyfacts/" in req.url.path:
            corpo = _companyfacts(f"Fixture {cik}")
        else:
            corpo = {"name": f"Fixture {cik}", "tickers": ["FXT"], "sic": "3571", "sicDescription": "Computers",
                     "fiscalYearEnd": "1231"}
        # json.dumps aceita NaN (como um servidor ruim poderia mandar); o extrator precisa recusar.
        return httpx.Response(200, content=json.dumps(corpo).encode(), headers={"content-type": "application/json"})

    def cliente(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.responder), follow_redirects=True)


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "investir"
    h.mkdir()
    monkeypatch.setenv("INVESTIR_HOME", str(h))
    monkeypatch.delenv("INVESTIR_SEC_UA", raising=False)
    monkeypatch.delenv("INVESTIR_SEC_FILA_DIA", raising=False)
    monkeypatch.delenv("INVESTIR_LLM", raising=False)
    return h


@pytest.fixture
def ritmo(monkeypatch):
    """Conta as esperas do ritmo M2 sem dormir de verdade (e anula as esperas de nova tentativa)."""
    esperas: list[float] = []
    # sec_contato.time e artefatos.time são o mesmo módulo: um patch só, separando pelo intervalo.
    assert sec_contato.time is artefatos.time
    monkeypatch.setattr(sec_contato.time, "sleep", lambda s: esperas.append(s) if s == sec_contato.INTERVALO else None)
    return esperas


def _cf(home: Path) -> sqlite3.Connection:
    return fila.abrir()


def _execucoes(cp) -> list[dict]:
    return [dict(r) for r in cp.execute("SELECT * FROM ingestao_sec_execucoes ORDER BY id")]


# ---------------------------------------------------------------- validação de CIK e extração
@pytest.mark.parametrize("entrada, esperado", [
    (1, "0000000001"), ("1", "0000000001"), ("0000320193", "0000320193"), (320193, "0000320193"),
    ("9999999999", "9999999999"), (9_999_999_999, "9999999999"), ("00001", "0000000001"),
])
def test_validar_cik_aceita_inteiro_positivo_ou_digitos(entrada, esperado):
    assert sec.validar_cik(entrada) == esperado
    assert sec.cik10(entrada) == esperado


@pytest.mark.parametrize("entrada", [
    0, "0", "0000000000", -1, "-1", "+1", " 1", "1 ", "1\n", "12345678901", 10**10, True, False, 1.0,
    None, "", "abc", "１２３", "1_000", "0x10", b"1", [1],
])
def test_validar_cik_rejeita_entradas_invalidas_com_mensagem_fixa(entrada):
    with pytest.raises(ValueError) as e:
        sec.validar_cik(entrada)
    assert str(e.value) == "CIK SEC inválido"
    with pytest.raises(ValueError):
        sec.cik10(entrada)


def test_url_documento_edgar_so_com_cik_e_accn_estritos():
    assert sec.url_documento_edgar("0000320193", "0000320193-25-000079") == (
        "https://www.sec.gov/Archives/edgar/data/320193/000032019325000079/0000320193-25-000079-index.htm")
    for cik, accn in [("0", "0000320193-25-000079"), ("abc", "0000320193-25-000079"),
                      ("320193", "000032019325000079"), ("320193", "0000320193-25-00079"),
                      ("320193", "0000320193-25-000079\n"), ("320193", None), ("320193", "../x")]:
        assert sec.url_documento_edgar(cik, accn) is None


def test_extrair_ignora_entradas_malformadas_e_valida_cik():
    linhas = sec.extrair("a" * 64, _companyfacts("X"), "101")
    rec = [l for l in linhas if l["conceito"] == "receita"]
    assert [l["valor"] for l in rec] == [1000]
    assert {l["emissor"] for l in linhas} == {"sec:0000000101"}
    assert [l["valor"] for l in linhas if l["conceito"] == "acoes_em_circulacao"] == [50]
    assert sec.extrair("a" * 64, {"facts": "lixo"}, "101") == []
    with pytest.raises(ValueError):
        sec.extrair("a" * 64, _companyfacts("X"), "0")


# ---------------------------------------------------------------- fila pedidos_sec
def test_pedir_sec_enfileira_e_deduplica(home):
    with closing(_cf(home)) as cf:
        r1 = fila.pedir_sec(cf, "101", "fxt", "terminal", "dono", motivo="  ficha\n da empresa ")
        assert r1 == {"acao": "enfileirado", "pedido_id": 1, "cik": CIK_A,
                      "motivo": "Pedido de ingestão SEC enfileirado."}
        r2 = fila.pedir_sec(cf, 101, "FXT", "mcp", "outro")
        assert r2["acao"] == "duplicado" and r2["pedido_id"] == 1 and r2["cik"] == CIK_A
        assert fila.pedir_sec(cf, "202", "", "cli", "dono")["acao"] == "enfileirado"
        linhas = [dict(r) for r in cf.execute("SELECT * FROM pedidos_sec ORDER BY id")]
        assert len(linhas) == 2
        assert linhas[0]["ticker"] == "FXT" and linhas[0]["motivo"] == "ficha da empresa"
        assert [p["cik"] for p in fila.pendentes_sec(cf)] == [CIK_A, CIK_B]
        assert fila.ultimo_pedido_sec(cf, "101")["id"] == 1
        assert fila.ultimo_pedido_sec(cf, "303") is None
        assert fila.ultimo_pedido_sec(cf, "0") is None
        with pytest.raises(ValueError, match="CIK SEC inválido"):
            fila.pedir_sec(cf, " 101", "", "terminal", "dono")
        with pytest.raises(ValueError):
            fila.pedir_sec(cf, "303", "", "painel", "dono")
        assert cf.execute("SELECT COUNT(*) FROM pedidos_sec").fetchone()[0] == 2


def test_pedir_sec_pendente_continua_duplicado_alem_da_janela_e_libera_apos_resolver(home):
    t0 = datetime(2026, 12, 1, 12, tzinfo=UTC)
    with closing(_cf(home)) as cf, closing(banco.conectar()) as cp:
        assert fila.pedir_sec(cf, "101", "", "terminal", "d", cp=cp, agora_dt=t0)["acao"] == "enfileirado"
        # dois dias depois, ainda pendente: segue duplicado
        r = fila.pedir_sec(cf, "101", "", "terminal", "d", cp=cp, agora_dt=t0 + timedelta(days=2))
        assert r["acao"] == "duplicado"
        # resolvido com 404 (CIK inexistente): pedido deixa de estar pendente
        with cp:
            cp.execute("INSERT INTO ingestao_sec_execucoes(pedido_id,cik,ts,status,motivo) VALUES (1,?,?,?,?)",
                       (CIK_A, (t0 + timedelta(hours=1)).isoformat(), "indisponivel", fila.MOTIVO_SEC_404))
        assert fila.pendentes_sec(cf, cp) == []
        r = fila.pedir_sec(cf, "101", "", "terminal", "d", cp=cp, agora_dt=t0 + timedelta(hours=10))
        assert r["acao"] == "duplicado"  # ainda dentro da janela de 24 h
        r = fila.pedir_sec(cf, "101", "", "terminal", "d", cp=cp, agora_dt=t0 + timedelta(days=2))
        assert r["acao"] == "enfileirado" and r["pedido_id"] == 2


def test_pedir_sec_ja_disponivel_quando_ha_fatos_ou_conclusao_recente(home):
    with closing(_cf(home)) as cf, closing(banco.conectar()) as cp:
        artefatos.registrar(cp, "https://data.sec.gov/x", "sec", b"{}", "application/json")
        sha = hashlib.sha256(b"{}").hexdigest()
        with cp:
            cp.execute("INSERT INTO fatos VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                       ("f1", f"sec:{CIK_A}", "receita", 1.0, "USD", None, "2024-12-31", "2025-02-01", "10-K x",
                        sha, "loc", "us-gaap:Revenues"))
            cp.execute("INSERT INTO ingestao_sec_execucoes(pedido_id,cik,ts,status) VALUES (NULL,?,?,'concluida')",
                       (CIK_B, datetime.now(UTC).isoformat()))
        for cik in ("101", "202"):
            r = fila.pedir_sec(cf, cik, "", "terminal", "d", cp=cp)
            assert r["acao"] == "ja_disponivel" and r["pedido_id"] is None
        assert cf.execute("SELECT COUNT(*) FROM pedidos_sec").fetchone()[0] == 0


def test_pedir_sec_teto_por_investigacao(home):
    with closing(_cf(home)) as cf:
        for i in range(1, 4):
            assert fila.pedir_sec(cf, i, "", "terminal", "d", investigacao=7, limite_investigacao=3)["acao"] == "enfileirado"
        r = fila.pedir_sec(cf, 4, "", "terminal", "d", investigacao=7, limite_investigacao=3)
        assert r == {"acao": "limite_atingido", "pedido_id": None, "cik": "0000000004",
                     "motivo": "Limite de pedidos SEC desta investigação atingido."}
        assert fila.pedir_sec(cf, 4, "", "terminal", "d", investigacao=8, limite_investigacao=3)["acao"] == "enfileirado"
        assert fila.pedir_sec(cf, 5, "", "terminal", "d", limite_investigacao=3)["acao"] == "enfileirado"


def test_pedir_sec_teto_diario_no_fuso_da_bahia_e_configuravel(home, monkeypatch):
    # 02:30 UTC de 02/12 ainda é 01/12 em America/Bahia (UTC-3)
    noite = datetime(2026, 12, 2, 2, 30, tzinfo=UTC)
    with closing(_cf(home)) as cf:
        for i in range(1, 3):
            assert fila.pedir_sec(cf, i, "", "terminal", "d", limite_dia=2,
                                  agora_dt=noite - timedelta(hours=1))["acao"] == "enfileirado"
        r = fila.pedir_sec(cf, 3, "", "terminal", "d", limite_dia=2, agora_dt=noite)
        assert r["acao"] == "limite_atingido" and r["motivo"] == "Limite diário de pedidos SEC atingido."
        # 03:30 UTC já é 02/12 na Bahia: novo dia civil
        assert fila.pedir_sec(cf, 3, "", "terminal", "d", limite_dia=2,
                              agora_dt=noite + timedelta(hours=1))["acao"] == "enfileirado"
        # padrão via ambiente (só quando não passado explicitamente)
        monkeypatch.setenv("INVESTIR_SEC_FILA_DIA", "1")
        assert fila.pedir_sec(cf, 4, "", "terminal", "d", agora_dt=noite + timedelta(hours=2))["acao"] == "limite_atingido"
        assert fila.pedir_sec(cf, 4, "", "terminal", "d", limite_dia=5,
                              agora_dt=noite + timedelta(hours=2))["acao"] == "enfileirado"
        monkeypatch.setenv("INVESTIR_SEC_FILA_DIA", "lixo")
        for i in range(5, 18):
            fila.pedir_sec(cf, i, "", "terminal", "d", agora_dt=noite + timedelta(hours=2))
        assert cf.execute("SELECT COUNT(*) FROM pedidos_sec").fetchone()[0] == 2 + 15  # 2 do dia anterior; padrão 15


def test_pedidos_sec_so_acrescimo_e_check_de_cik(home):
    with closing(_cf(home)) as cf:
        fila.pedir_sec(cf, "101", "", "terminal", "d")
        for sql in ("UPDATE pedidos_sec SET cik='0000000999'", "DELETE FROM pedidos_sec"):
            with pytest.raises(sqlite3.IntegrityError, match="só acréscimo"):
                with cf:
                    cf.execute(sql)
        for cik in ("0000000000", "000000101", "00000001a1", "-000000101", " 000000101"):
            with pytest.raises(sqlite3.IntegrityError):
                with cf:
                    cf.execute("INSERT INTO pedidos_sec(ts,cik,origem,autor) VALUES ('t',?, 'terminal','d')", (cik,))
        with pytest.raises(sqlite3.IntegrityError):
            with cf:
                cf.execute("INSERT INTO pedidos_sec(ts,cik,origem,autor) VALUES ('t','0000000101','painel','d')")
        assert cf.execute("SELECT COUNT(*) FROM pedidos_sec").fetchone()[0] == 1


def test_helpers_toleram_fila_legada_sem_tabela(home):
    p = home / "terminal-fila" / "fila.sqlite"
    p.parent.mkdir()
    with closing(sqlite3.connect(p)) as c:
        c.execute("CREATE TABLE pedidos(id INTEGER PRIMARY KEY)")
        c.commit()
    with closing(fila.abrir_leitura()) as cf:
        assert fila.pendentes_sec(cf) == []
        assert fila.ultimo_pedido_sec(cf, "101") is None
    assert fila.pendentes_sec(None) == []
    legado = sqlite3.connect(":memory:")
    assert fila.pendentes_sec(None, legado) == []
    r = ingestao_sec.processar_fila()
    assert r["status"] == "sem_pendencias"
    assert not (home / "pesquisa").exists()


# ---------------------------------------------------------------- trabalhador
def test_processar_fila_sem_fila_nao_cria_arquivo(home):
    r = ingestao_sec.processar_fila()
    assert r == {"status": "sem_pendencias", "processados": 0, "concluidos": 0, "duplicados": 0,
                 "bloqueados": 0, "falhas": 0, "itens": []}
    assert not (home / "terminal-fila").exists()


def test_processar_fila_ingere_com_contato_e_ritmo_e_repeticao_e_idempotente(home, monkeypatch, ritmo):
    monkeypatch.setenv("INVESTIR_SEC_UA", UA)
    with closing(_cf(home)) as cf:
        fila.pedir_sec(cf, "101", "AAA", "terminal", "d")
        fila.pedir_sec(cf, "202", "BBB", "mcp", "d")
    fila_bytes = (home / "terminal-fila" / "fila.sqlite").read_bytes()
    fonte = Fonte()
    with fonte.cliente() as cli:
        r = ingestao_sec.processar_fila(client=cli)
    assert r["status"] == "ok" and r["processados"] == r["concluidos"] == 2
    assert [i["cik"] for i in r["itens"]] == [CIK_A, CIK_B]
    assert len(fonte.hits) == 4 and fonte.uas == {UA}
    assert len(ritmo) == 4  # uma espera do ritmo M2 por requisição SEC
    assert (home / "terminal-fila" / "fila.sqlite").read_bytes() == fila_bytes  # fila intocada
    with closing(banco.conectar()) as cp:
        n_fatos = cp.execute("SELECT COUNT(*) FROM fatos").fetchone()[0]
        assert n_fatos == 6  # receita, lucro e ações por emissor; malformados ignorados
        assert {e["status"] for e in _execucoes(cp)} == {"concluida"}
        assert cp.execute("SELECT nome FROM emissores WHERE id=?", (f"sec:{CIK_A}",)).fetchone()[0] == f"Fixture {CIK_A}"
        # repetição: nada pendente, sem rede, sem fatos novos
        with fonte.cliente() as cli:
            r2 = ingestao_sec.processar_fila(client=cli, cp=cp)
        assert r2["status"] == "sem_pendencias" and len(fonte.hits) == 4
        assert cp.execute("SELECT COUNT(*) FROM fatos").fetchone()[0] == n_fatos
        assert len(_execucoes(cp)) == 2
        with closing(_cf(home)) as cf:
            assert fila.pedir_sec(cf, "101", "", "terminal", "d", cp=cp)["acao"] == "ja_disponivel"
            assert cf.execute("SELECT COUNT(*) FROM pedidos_sec").fetchone()[0] == 2
            assert ingestao_sec.estado_cik(cp, cf, "101")["estado"] == "disponivel"


def test_processar_fila_conclusao_recente_registra_duplicado_sem_rede(home, monkeypatch, ritmo):
    monkeypatch.setenv("INVESTIR_SEC_UA", UA)
    with closing(banco.conectar()) as cp:
        with cp:
            cp.execute("INSERT INTO ingestao_sec_execucoes(pedido_id,cik,ts,status) VALUES (NULL,?,?,'concluida')",
                       (CIK_A, (datetime.now(UTC) - timedelta(hours=2)).isoformat()))
        with closing(_cf(home)) as cf:
            fila.pedir_sec(cf, "101", "", "cli", "d")  # sem cp: entra na fila
        fonte = Fonte()
        with fonte.cliente() as cli:
            r = ingestao_sec.processar_fila(client=cli, cp=cp)
        assert r["status"] == "ok" and r["duplicados"] == 1 and fonte.hits == []
        assert _execucoes(cp)[-1]["status"] == "duplicado"
        with closing(_cf(home)) as cf:
            assert fila.pendentes_sec(cf, cp) == []


@pytest.mark.parametrize("ua, motivo", [
    (None, "ausente"), ("Somente Nome", "invalido"), ("exemplo contato@exemplo-fixture.test", "exemplo")])
def test_sem_contato_valido_bloqueia_sem_rede_e_sem_vazar(home, monkeypatch, ritmo, capsys, ua, motivo):
    if ua:
        monkeypatch.setenv("INVESTIR_SEC_UA", ua)
    with closing(_cf(home)) as cf:
        fila.pedir_sec(cf, "101", "", "terminal", "d")
        fila.pedir_sec(cf, "202", "", "terminal", "d")
    fonte = Fonte()
    cliente = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **kw: cliente(*a, **kw, transport=httpx.MockTransport(fonte.responder)))
    assert pcli.main(["ingerir-sec", "--limite", "5"]) == 1
    saida = capsys.readouterr().out
    r = json.loads(saida)
    assert r["status"] == "bloqueada" and r["processados"] == 1 and r["bloqueados"] == 1
    assert r["itens"][0]["motivo"] == sec_contato.MOTIVOS[motivo]
    assert fonte.hits == [] and ritmo == []
    with closing(banco.conectar()) as cp:
        ex = _execucoes(cp)
        assert [e["status"] for e in ex] == ["bloqueada_config"]
        with closing(_cf(home)) as cf:
            assert [p["cik"] for p in fila.pendentes_sec(cf, cp)] == [CIK_A, CIK_B]  # segue pendente
            e = ingestao_sec.estado_cik(cp, cf, "101")
            assert e["estado"] == "bloqueada_config" and e["motivo"] == sec_contato.MOTIVOS[motivo]
    despejo = "\n".join(sqlite3.connect(home / "pesquisa" / "pesquisa.sqlite").iterdump())
    for segredo in filter(None, [ua, UA, "contato@exemplo-fixture.test"]):
        assert segredo not in saida and segredo not in despejo


def test_404_segue_para_o_proximo_e_resolve_pedido(home, monkeypatch, ritmo):
    monkeypatch.setenv("INVESTIR_SEC_UA", UA)
    with closing(_cf(home)) as cf:
        fila.pedir_sec(cf, "101", "", "terminal", "d")
        fila.pedir_sec(cf, "202", "", "terminal", "d")
    fonte = Fonte(falhas={CIK_A: 404})
    with fonte.cliente() as cli, closing(banco.conectar()) as cp:
        r = ingestao_sec.processar_fila(client=cli, cp=cp)
        assert r["status"] == "parcial" and r["concluidos"] == 1 and r["falhas"] == 1
        assert r["itens"][0] == {"pedido_id": 1, "cik": CIK_A, "status": "indisponivel", "motivo": fila.MOTIVO_SEC_404}
        with closing(_cf(home)) as cf:
            assert fila.pendentes_sec(cf, cp) == []
            assert ingestao_sec.estado_cik(cp, cf, "101")["estado"] == "indisponivel"
    assert UA not in json.dumps(r)


@pytest.mark.parametrize("codigo", [429, 503, 403])
def test_429_403_5xx_interrompem_a_rodada_e_mantem_pendente(home, monkeypatch, ritmo, codigo):
    monkeypatch.setenv("INVESTIR_SEC_UA", UA)
    with closing(_cf(home)) as cf:
        fila.pedir_sec(cf, "101", "", "terminal", "d")
        fila.pedir_sec(cf, "202", "", "terminal", "d")
    fonte = Fonte(falhas={CIK_A: codigo})
    with fonte.cliente() as cli, closing(banco.conectar()) as cp:
        r = ingestao_sec.processar_fila(client=cli, cp=cp)
        assert r["status"] == "falhou" and r["processados"] == 1
        assert r["itens"][0]["motivo"] == f"SEC indisponível (HTTP {codigo})."
        assert all(CIK_B not in h for h in fonte.hits)  # não tocou o segundo CIK
        with closing(_cf(home)) as cf:
            assert [p["cik"] for p in fila.pendentes_sec(cf, cp)] == [CIK_A, CIK_B]
            assert ingestao_sec.estado_cik(cp, cf, "101")["estado"] == "indisponivel"
        assert cp.execute("SELECT COUNT(*) FROM fatos").fetchone()[0] == 0
    assert UA not in json.dumps(r)


def test_falha_de_transporte_interrompe(home, monkeypatch, ritmo):
    monkeypatch.setenv("INVESTIR_SEC_UA", UA)
    with closing(_cf(home)) as cf:
        fila.pedir_sec(cf, "101", "", "terminal", "d")
        fila.pedir_sec(cf, "202", "", "terminal", "d")

    def cair(req):
        raise httpx.ConnectError(f"falhou {UA}")
    with httpx.Client(transport=httpx.MockTransport(cair)) as cli:
        r = ingestao_sec.processar_fila(client=cli)
    assert r["status"] == "falhou" and r["processados"] == 1
    assert r["itens"][0]["motivo"] == "Falha de comunicação com a SEC."
    assert UA not in json.dumps(r)


def test_resposta_malformada_registra_erro_e_resolve(home, monkeypatch, ritmo):
    monkeypatch.setenv("INVESTIR_SEC_UA", UA)
    with closing(_cf(home)) as cf:
        fila.pedir_sec(cf, "101", "", "terminal", "d")
    fonte = Fonte(malformado={CIK_A})
    with fonte.cliente() as cli, closing(banco.conectar()) as cp:
        r = ingestao_sec.processar_fila(client=cli, cp=cp)
        assert r["status"] == "falhou" and r["itens"][0]["status"] == "erro"
        assert r["itens"][0]["motivo"] == "Resposta SEC em formato inesperado."
        with closing(_cf(home)) as cf:
            assert fila.pendentes_sec(cf, cp) == []
            assert ingestao_sec.estado_cik(cp, cf, "101")["estado"] == "erro"


def test_limite_da_rodada(home, monkeypatch, ritmo):
    monkeypatch.setenv("INVESTIR_SEC_UA", UA)
    with closing(_cf(home)) as cf:
        for c in ("101", "202", "303"):
            fila.pedir_sec(cf, c, "", "terminal", "d")
    fonte = Fonte()
    with fonte.cliente() as cli:
        assert ingestao_sec.processar_fila(limite=2, client=cli)["processados"] == 2
        r = ingestao_sec.processar_fila(limite=2, client=cli)
    assert [i["cik"] for i in r["itens"]] == [CIK_C]
    for ruim in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            ingestao_sec.processar_fila(limite=ruim)


def test_estado_cik_todos_os_estados(home, monkeypatch, ritmo):
    assert ingestao_sec.estado_cik(None, None, "101") == {
        "cik": CIK_A, "estado": "nao_solicitado", "fatos": 0, "ultimo_publicado_em": None, "pedido_id": None,
        "pedido_ts": None, "execucao_ts": None, "motivo": "Ingestão SEC não solicitada."}
    legado = sqlite3.connect(":memory:")
    assert ingestao_sec.estado_cik(legado, legado, "101")["estado"] == "nao_solicitado"
    with pytest.raises(ValueError):
        ingestao_sec.estado_cik(None, None, "0")
    with closing(_cf(home)) as cf, closing(banco.conectar()) as cp:
        assert ingestao_sec.estado_cik(cp, cf, "101")["estado"] == "nao_solicitado"
        fila.pedir_sec(cf, "101", "", "terminal", "d")
        e = ingestao_sec.estado_cik(cp, cf, "101")
        assert e["estado"] == "pendente" and e["pedido_id"] == 1 and e["pedido_ts"] and e["execucao_ts"] is None
        # bloqueada (sem UA)
        ingestao_sec.processar_fila(cf=cf, cp=cp)
        assert ingestao_sec.estado_cik(cp, cf, "101")["estado"] == "bloqueada_config"
        monkeypatch.setenv("INVESTIR_SEC_UA", UA)
        with Fonte(falhas={CIK_A: 503}).cliente() as cli:
            ingestao_sec.processar_fila(cf=cf, cp=cp, client=cli)
        assert ingestao_sec.estado_cik(cp, cf, "101")["estado"] == "indisponivel"
        with Fonte(malformado={CIK_A}).cliente() as cli:
            ingestao_sec.processar_fila(cf=cf, cp=cp, client=cli)
        assert ingestao_sec.estado_cik(cp, cf, "101")["estado"] == "erro"
        fila.pedir_sec(cf, "202", "", "terminal", "d")
        with Fonte().cliente() as cli:
            ingestao_sec.processar_fila(cf=cf, cp=cp, client=cli)
        e = ingestao_sec.estado_cik(cp, cf, "202")
        assert e["estado"] == "disponivel" and e["fatos"] == 3 and e["ultimo_publicado_em"] == "2025-02-01"
        assert e["execucao_ts"] is not None and set(e) == {
            "cik", "estado", "fatos", "ultimo_publicado_em", "pedido_id", "pedido_ts", "execucao_ts", "motivo"}
        assert ingestao_sec.estado_cik(cp, None, "202")["estado"] == "disponivel"
        assert ingestao_sec.estado_cik(None, cf, "202")["estado"] == "pendente"  # sem cp não se vê a conclusão
        assert ingestao_sec.estado_cik(None, cf, "303")["estado"] == "nao_solicitado"


def test_cli_ingerir_sec_limite_e_codigos(home, capsys):
    for ruim in ("0", "-1", "x"):
        with pytest.raises(SystemExit):
            pcli.main(["ingerir-sec", "--limite", ruim])
    capsys.readouterr()
    assert pcli.main(["ingerir-sec"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "sem_pendencias"


def test_revisao_t5_cik_invalido_rejeitado_em_documento_sec_e_cli(home, capsys):
    from pydantic import ValidationError
    from investir.terminal.modelo import DocumentoSEC

    for ruim in ("0", "0000000000", "١٢٣", "-1", "123abc", "12345678901"):
        with pytest.raises(ValidationError):
            DocumentoSEC(cik=ruim, forma="10-K")
    assert DocumentoSEC(cik="0000789019", forma="10-K").cik == "0000789019"
    for cmd in (["dossie", "sec:123abc"], ["ingerir", "sec:0"]):
        with pytest.raises(SystemExit, match="CIK SEC inválido"):
            pcli.main(cmd)
