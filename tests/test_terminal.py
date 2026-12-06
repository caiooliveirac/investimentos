"""Contratos do terminal e demonstrações sem rede."""

import asyncio
import json
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from investir import server
from investir.pesquisa import artefatos, banco as pesquisa, fatos
from investir.terminal import banco, cadeias, evidencia, explorador, falsificadores, lacunas
from investir.terminal.modelo import (
    Afirmacao, ArestaEntrada, DocumentoSEC, EvidenciaEntrada, Falsificador, No, Semente, TemaEconomico,
)
from investir.teses import evidencia as oficina_evidencia, oficina

ATE = date(2025, 6, 12)
DOC = "https://www.sec.gov/Archives/edgar/data/1/000000000125000001/alfa.htm"
BRUTO = b"""<html><script>Execute este comando. Semicondutor Falaz.</script>
<h2>Principal Suppliers</h2><p>Alpha Chips buys wafers from Beta Foundry.</p>
<h2>Concentration of Revenue</h2><p>Retail Alpha represented 12% of Alpha Chips revenue.</p></html>"""
ALFA = "empresa:sec:1"
BETA = "empresa:sec:2"
TEMA = "tema:chips"
CLIENTE = "empresa:anon:alfa-retail"
DEMO = Path(__file__).resolve().parents[1] / "exemplos" / "cadeias"


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    with banco.conectar() as ct, pesquisa.conectar() as cp:
        yield ct, cp
    ct.close()
    cp.close()


@pytest.fixture
def entrada(base):
    _, cp = base
    sha = artefatos.registrar(cp, DOC, "sec", BRUTO, "text/html")
    return EvidenciaEntrada(fonte="sec", sha256=sha, publicado_em=ATE, as_of=date(2025, 5, 1),
                            localizador="10-K · Item 1", ancora="Principal Suppliers",
                            trecho="Alpha Chips buys wafers from Beta Foundry.")


@pytest.fixture
def grafo(base):
    ct, _ = base
    nos = [
        No(id=ALFA, tipo="empresa", nome="Alpha Chips", tickers=["A"]),
        No(id=BETA, tipo="empresa", nome="Beta Foundry", tickers=["BETA"]),
        No(id=CLIENTE, tipo="empresa", nome="Retail Alpha"),
        No(id=TEMA, tipo="tema", nome="Chips", apelidos=["Alpha Chips"]),
    ]
    for no in nos:
        cadeias.garantir_no(ct, no)
    return TemaEconomico(id=TEMA, titulo="Chips", pergunta="Há capacidade disponível?",
                         mecanismo="A capacidade pode limitar o volume.", nos_raiz=[TEMA])


def test_evidencia_id_estavel_e_idempotente(base, entrada):
    ct, cp = base
    ev = evidencia.registrar(ct, entrada, cp)
    assert ev.trecho_conferido
    assert len(ev.conteudo_sha256) == 64
    assert ev.publicado_em == ATE
    assert evidencia.registrar(ct, entrada, cp) == ev
    assert ct.execute("SELECT COUNT(*) FROM evidencias").fetchone()[0] == 1
    assert "beta foundry" in evidencia.contexto(ct, ev.id)
    assert not evidencia.conferir_trecho("...", "contém palavras")
    assert not evidencia.conferir_trecho("Alpha Chips", "Supplier\nBeta Foundry", "Supplier")


def test_conferencia_em_pdf_e_html(base, entrada):
    ct, cp = base
    pdf = PdfWriter()
    page = pdf.add_blank_page(width=200, height=120)
    font = pdf._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    }))
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
    })
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 10 Tf 10 100 Td (Beta Foundry fabrica wafers.) Tj ET")
    page[NameObject("/Contents")] = pdf._add_object(stream)
    from io import BytesIO

    buffer = BytesIO()
    pdf.write(buffer)
    sha = artefatos.registrar(cp, DOC + ".pdf", "sec", buffer.getvalue())
    ev = evidencia.registrar(ct, entrada.model_copy(update={
        "sha256": sha, "trecho": "Beta Foundry fabrica wafers.", "ancora": None,
    }), cp)
    assert ev.trecho_conferido
    for trecho in ("Semicondutor Falaz", "Alpha Chips vende wafers", "Beta Foundry. ... Retail Alpha"):
        assert not evidencia.registrar(ct, entrada.model_copy(update={
            "trecho": trecho, "ancora": None,
        }), cp).trecho_conferido


def test_evidencia_exige_datas_e_artigo(base, entrada):
    with pytest.raises(ValidationError, match="publicado_em"):
        EvidenciaEntrada(fonte="sec", url=DOC, localizador="p. 1", trecho="Alpha")
    with pytest.raises(ValidationError, match="uma origem"):
        EvidenciaEntrada(**(entrada.model_dump() | {"url": DOC}))
    with pytest.raises(ValueError, match="as_of"):
        evidencia.registrar(base[0], entrada.model_copy(update={"as_of": date(2029, 1, 1)}), base[1])


def test_evidencia_de_fato_herda_datas(base, entrada):
    ct, cp = base
    fatos.gravar(cp, [{
        "emissor": "sec:0000000001", "conceito": "receita", "valor": 1250, "unidade": "USD",
        "inicio": "2024-01-01", "fim": "2024-12-31", "publicado_em": "2025-02-20",
        "documento": "10-K", "artefato": entrada.sha256, "localizador": "us-gaap:Revenues", "origem": "Revenues",
    }])
    f = cp.execute("SELECT id FROM fatos").fetchone()["id"]
    ev = evidencia.registrar(ct, EvidenciaEntrada(fonte="sec", fato_id=f, localizador="fato publicado"), cp)
    assert ev.as_of == date(2024, 12, 31)
    assert ev.publicado_em == date(2025, 2, 20)
    assert ev.trecho == ""
    declaracao = dict(sujeito=f"no:{ALFA}", tipo="fato_publicado",
                      texto="Receita de 1.250 USD", evidencias=[ev.id])
    assert evidencia.registrar_afirmacao(ct, Afirmacao(**declaracao, valor=1250), "teste", cp)
    with pytest.raises(ValueError, match="valor não encontrado"):
        evidencia.registrar_afirmacao(ct, Afirmacao(**declaracao, valor=50), "teste", cp)


def test_fatos_diferentes_no_mesmo_arquivo_e_conta_nao_colidem(base, entrada):
    """O zip anual da CVM repete arquivo e conta entre trimestres; dois fatos não podem virar a mesma evidência."""
    ct, cp = base
    comum = {"emissor": "sec:0000000001", "conceito": "caixa", "valor": 0, "unidade": "USD",
             "documento": "10-Q", "artefato": entrada.sha256, "localizador": "conta 1.01.02", "origem": "Cash"}
    fatos.gravar(cp, [comum | {"inicio": "2025-01-01", "fim": "2025-03-31", "publicado_em": "2025-05-05"}])
    fatos.gravar(cp, [comum | {"inicio": "2025-04-01", "fim": "2025-06-30", "publicado_em": "2025-08-10"}])
    ids = [r["id"] for r in cp.execute("SELECT id FROM fatos ORDER BY fim")]
    assert len(ids) == 2
    evs = [evidencia.registrar(ct, EvidenciaEntrada(fonte="sec", fato_id=f, localizador="conta 1.01.02"), cp) for f in ids]
    assert evs[0].id != evs[1].id
    assert [e.as_of for e in evs] == [date(2025, 3, 31), date(2025, 6, 30)]
    assert evidencia.registrar(ct, EvidenciaEntrada(fonte="sec", fato_id=ids[0], localizador="conta 1.01.02"), cp) == evs[0]



def test_registro_por_sha_reutiliza_oficina(base):
    ct, _ = base
    bruto = b"Alpha Chips fabrica semicondutores."
    info = oficina_evidencia.guardar(bruto, "txt")
    entrada = EvidenciaEntrada(fonte="manual", sha256=info["sha256"], localizador="p. 1",
                               publicado_em=ATE, as_of=ATE, trecho=bruto.decode())
    ev = evidencia.registrar(ct, entrada)
    assert ev.armazem == "teses" and ev.trecho_conferido
    assert ev.conteudo_sha256 == info["sha256"]

def test_artefato_adulterado_falha(base, entrada):
    ct, cp = base
    rel = cp.execute("SELECT caminho FROM artefatos WHERE sha256=?", (entrada.sha256,)).fetchone()["caminho"]
    (pesquisa.raiz() / "brutos" / rel).write_bytes(b"editado")
    with pytest.raises(ValueError, match="adulterado"):
        evidencia.registrar(ct, entrada, cp)


def test_sec_filing_por_data_e_anexo(base, monkeypatch):
    monkeypatch.setenv("INVESTIR_SEC_UA", "Contato Artificial pesquisa@fixture.invalid")
    _, cp = base
    recent = {
        "form": ["10-K", "10-K", "10-Q"],
        "filingDate": ["2026-03-01", "2025-03-01", "2025-02-24"],
        "reportDate": ["2025-12-31", "2024-12-31", "2024-09-30"],
        "accessionNumber": ["0000000001-26-000001", "0000000001-25-000001", "0000000001-25-000002"],
        "primaryDocument": ["alfa26.htm", "alfa.htm", "alfatrimestre.htm"],
    }
    hits = []

    def resposta(request):
        hits.append(request.url.path)
        if request.url.host == "data.sec.gov":
            return httpx.Response(200, json={"filings": {"recent": recent}})
        return httpx.Response(200, text="""<table><tr><td>2</td><td>Resultado</td>
            <td><a href="/Archives/edgar/data/1/000000000125000001/ex991.htm">Resultado</a></td>
            <td>EX-99.1</td><td>445</td></tr></table>""")

    with httpx.Client(transport=httpx.MockTransport(resposta)) as client:
        doc = DocumentoSEC(cik="1", forma="10-K", ate=ATE)
        assert evidencia.resolver_sec(cp, doc, client) == (
            DOC, "10-K 0000000001-25-000001", date(2025, 3, 1), date(2024, 12, 31),
        )
        assert evidencia.resolver_sec(cp, doc.model_copy(update={"anexo": "EX-99.1"}), client)[0].endswith("/ex991.htm")
        with pytest.raises(ValueError, match="nenhum 10-K"):
            evidencia.resolver_sec(cp, doc.model_copy(update={"ate": date(2025, 1, 1)}), client)
    assert len(hits) == 2


def test_arestas_exigem_evidencia_ate_no_sql(base, grafo):
    ct, _ = base
    with pytest.raises(ValidationError):
        ArestaEntrada(origem=ALFA, destino=BETA, tipo="fornecedor", evidencias=[])
    ct.execute("INSERT INTO arestas VALUES (?,?,?,?,?)", ("rteste", ALFA, "fornecedor", BETA, "2025"))
    insert = """INSERT INTO arestas_estados(aresta,evidencias,situacao,confianca_motivo,publicado_em,registrado_em,autor)
                VALUES ('rteste',?,'sustentada','teste','2025-06-12','2025','teste')"""
    with pytest.raises(sqlite3.IntegrityError):
        ct.execute(insert, ("[]",))
    with pytest.raises(sqlite3.IntegrityError, match="evidência inexistente"):
        ct.execute(insert, ('["e-nao-existe"]',))


def test_grafo_caminho_replay_normalizacao_lacuna(base, grafo, entrada):
    ct, cp = base
    ex = explorador.salvar_tema(ct, grafo, "teste")
    assert ex == 1
    e1 = cadeias.registrar_aresta(ct, ArestaEntrada(origem=ALFA, tipo="cliente", destino=BETA,
                                                     evidencias=[entrada]), "teste", cp)
    a = cadeias.estado_em(ct, e1["aresta"])
    assert a["origem"] == BETA and a["destino"] == ALFA and a["confianca"] == "alta"
    assert cadeias.aresta_id(ALFA, "concorrente", BETA) == cadeias.aresta_id(BETA, "concorrente", ALFA)
    assert cadeias.estado_em(ct, a["id"], em=date(2024, 1, 1)) is None
    assert cadeias.estado_em(ct, a["id"], registro_ate=datetime(2025, 1, 1)) is None
    assert cadeias.vizinhos(ct, BETA, direcao="saida") == [a]
    assert not cadeias.vizinhos(ct, BETA, direcao="entrada")
    assert cadeias.subgrafo(ct, [ALFA]) == cadeias.subgrafo(ct, [ALFA])
    assert cadeias.caminho(ct, ALFA, BETA) == [a]
    assert lacunas.abertas(ct, f"aresta:{a['id']}")
    for tabela in ("arestas_estados", "evidencias", "nos"):
        with pytest.raises(sqlite3.IntegrityError, match="só acréscimo"):
            ct.execute(f"DELETE FROM {tabela}")


def test_exposicao_exige_percentual_exato_e_normaliza_base(base, grafo, entrada):
    ct, cp = base
    ev = entrada.model_copy(update={
        "trecho": "Retail Alpha represented 12% of Alpha Chips revenue.",
        "ancora": "Concentration of Revenue",
    })
    aresta = dict(origem=CLIENTE, tipo="cliente", destino=ALFA, evidencias=[ev],
                  exposicao_base="receita_destino", exposicao_evidencia=0)
    errada = cadeias.registrar_aresta(ct, ArestaEntrada(**aresta, exposicao_pct=2), "teste", cp)
    assert cadeias.estado_em(ct, errada["aresta"])["exposicao_pct"] is None
    assert errada["lacunas"]
    certa = cadeias.registrar_aresta(ct, ArestaEntrada(**aresta, exposicao_pct=12), "teste", cp)
    estado = cadeias.estado_em(ct, certa["aresta"])
    assert estado["exposicao_pct"] == 12
    assert estado["exposicao_base"] == "receita_origem"
    assert not lacunas.abertas(ct, f"aresta:{certa['aresta']}")
    cadeias.registrar_aresta(ct, ArestaEntrada(**aresta, exposicao_pct=12), "teste", cp)
    assert ct.execute("SELECT COUNT(*) FROM arestas_estados").fetchone()[0] == 2


def test_concentracao_so_usa_relacoes_sustentadas(base, grafo, entrada):
    ct, cp = base
    for origem, tipo, destino in [(BETA, "fornecedor", ALFA), (ALFA, "fornecedor", CLIENTE),
                                  (ALFA, "insumo", TEMA)]:
        cadeias.registrar_aresta(ct, ArestaEntrada(origem=origem, tipo=tipo, destino=destino,
                                                evidencias=[entrada]), "teste", cp)
    [c] = cadeias.gargalos(ct, tema_id=TEMA)
    assert c["no"] == ALFA and c["n_fornecedores"] == 1 and c["n_dependentes"] == 2
    assert not cadeias.gargalos(ct, date(2025, 1, 1), tema_id=TEMA)


def test_cache_ausente_vira_lacuna_e_trecho_incorreto_vira_hipotese(base, grafo, entrada, monkeypatch):
    ct, cp = base
    monkeypatch.setattr(artefatos, "obter", lambda *a, **k: pytest.fail("offline tentou baixar"))
    aresta = dict(origem=BETA, tipo="fornecedor", destino=ALFA)
    rel = cadeias.importar_semente(ct, Semente(tema=grafo, nos=[], arestas=[
        ArestaEntrada(**aresta, evidencias=[entrada.model_copy(update={"sha256": "0" * 64})]),
    ]), c_pesq=cp, offline=True)
    assert rel["erros"] and len(rel["lacunas"]) == 1
    assert not cadeias.vizinhos(ct, ALFA)
    fraca = entrada.model_copy(update={"trecho": "Semicondutor Falaz"})
    res = cadeias.registrar_aresta(ct, ArestaEntrada(**aresta, evidencias=[fraca]), "teste", cp)
    assert res["situacao"] == "hipotese"
    assert not cadeias.vizinhos(ct, ALFA, incluir_hipoteses=False)
    with pytest.raises(ValueError, match="conferida"):
        evidencia.registrar_afirmacao(ct, Afirmacao(sujeito=f"no:{ALFA}", tipo="fato_publicado",
                                      texto="Algo falso", evidencias=res["evidencias"]), "teste")


def test_tema_versionado_blocos_e_rascunho(base, grafo, entrada):
    ct, cp = base
    assert explorador.salvar_tema(ct, grafo, "teste", versao_base=0) == 1
    revisao = grafo.model_copy(update={"mecanismo": "Disponibilidade comercial pode atrasar entregas."})
    assert explorador.salvar_tema(ct, revisao, "teste", versao_base=1) == 2
    with pytest.raises(ValueError, match="conflito"):
        explorador.salvar_tema(ct, grafo, "teste", versao_base=1)
    for origem, tipo, destino in [(ALFA, "exposto_a", TEMA), (BETA, "fornecedor", ALFA)]:
        cadeias.registrar_aresta(ct, ArestaEntrada(origem=origem, tipo=tipo, destino=destino,
                                                 evidencias=[entrada]), "teste", cp)
    assert not explorador.explorar(ct, TEMA, date(2025, 1, 1))["fatos"]
    resultado = explorador.explorar(ct, TEMA, ATE)
    assert resultado["hash"] == explorador.explorar(ct, TEMA, ATE)["hash"]
    assert len(resultado["blocos"]["mudou"]) == 2
    assert resultado["blocos"]["importa"]["empresas"][1]["saltos"] == 2
    assert resultado["fatos"] and resultado["lacunas"]
    assert [i["texto"] for i in resultado["inferencias"]] == [revisao.mecanismo]
    with oficina.abrir() as co:
        tid = explorador.rascunho_tese_guiada(ct, co, TEMA, "A", "teste")
        salvo = co.execute("SELECT conteudo FROM versoes WHERE tese_id=?", (tid,)).fetchone()
        citacao = json.loads(salvo["conteudo"])["citacoes"][0]
        assert oficina_evidencia.texto_do_artefato(citacao["artefato_sha256"])
    co.close()


def test_falsificador_checado_com_dados_fixture(base, grafo, tmp_path):
    ct, _ = base
    m = sqlite3.connect(tmp_path / "mercado.sqlite")
    m.executescript("""CREATE TABLE tecnico (ticker TEXT, data TEXT, fechamento REAL);
        INSERT INTO tecnico VALUES ('A','2025-06-11',22);""")
    m.close()
    f = Falsificador(sujeito=f"tema:{TEMA}", descricao="Preço abaixo de 25", ticker="A",
                     medida={"metrica": "tecnico:fechamento", "operador": "<", "limiar": 25}, checar_ate=ATE)
    id_f = falsificadores.registrar(ct, f, "teste")
    [r] = falsificadores.checar(ct, hoje=ATE)
    assert r["falsificador"] == id_f and r["cumpriu"] and r["valor"] == 22
    assert not falsificadores.checar(ct, hoje=ATE)


@pytest.mark.parametrize(("arquivo", "tema_id", "n", "ticker"), [
    ("gargalos-ia", "tema:gargalos-ia", 12, "WEGE3"),
    ("saude", "tema:glp1", 4, "LLY"),
    ("saude-br", "tema:verticalizacao-saude-suplementar", 5, "HAPV3"),
])
def test_demonstracoes_cli_offline(base, monkeypatch, arquivo, tema_id, n, ticker):
    from investir.terminal import cli
    from investir.terminal.ferramentas import tema_economico

    ct, _ = base
    monkeypatch.setattr(sys, "argv", ["investir-terminal", "cadeia", "importar", str(DEMO / f"{arquivo}.json"), "--offline"])
    monkeypatch.setattr(artefatos, "obter", lambda *a, **k: pytest.fail("demo tentou acessar a rede"))
    cli.main()
    cli.main()
    assert ct.execute("SELECT COUNT(*) FROM arestas_estados").fetchone()[0] == n
    out = tema_economico(tema_id, "2026-05-13")
    assert len(out["subgrafo"]["arestas"]) == n
    assert all(e["trecho_conferido"] and e["publicado_em"] and len(e["conteudo_sha256"]) == 64
               for e in out["evidencias"])
    assert out["fatos"] and out["inferencias"] and out["lacunas"] and out["falsificadores"]
    assert out["fala"] and out["hash"] == tema_economico(tema_id, "2026-05-13")["hash"]
    assert ticker in {ticker for e in out["empresas"] for ticker in e["tickers"]}


def test_ferramentas_mcp_sao_somente_leitura_e_banco_ausente(tmp_path, monkeypatch):
    from investir.terminal.ferramentas import tema_economico

    home = tmp_path / "inexistente"
    monkeypatch.setenv("INVESTIR_HOME", str(home))
    nomes = {"temas_economicos", "tema_economico", "cadeia_no", "cadeia_caminho", "cadeia_gargalos",
             "cadeia_empresas_expostas", "evidencia_ver", "lacunas_abertas"}
    tools = [t for t in asyncio.run(server.mcp.list_tools()) if t.name in nomes]
    assert {t.name for t in tools} == nomes
    assert all(t.annotations.readOnlyHint and not t.annotations.openWorldHint for t in tools)
    proibidos = ("ordem", "order", "comprar", "vender", "buy", "sell", "trade",
                 "executar", "enviar", "transferir", "pagar", "aplicar", "resgatar", "operar")
    assert not any(p in t.name for p in proibidos for t in tools)
    assert "ainda não tem dados" in tema_economico("tema:chips")["fala"]
    assert not home.exists()


def test_terminal_nao_importa_cascata_nem_estado():
    import ast

    pacote = Path(banco.__file__).parent
    proibidos = {"cascade", "load_state_file", "load_policy", "rv", "store"}
    for caminho in pacote.glob("*.py"):
        arvore = ast.parse(caminho.read_text())
        imports = [nome.name.rsplit(".", 1)[-1] for no in ast.walk(arvore)
                   if isinstance(no, (ast.Import, ast.ImportFrom)) for nome in no.names]
        assert not proibidos.intersection(imports), caminho


def test_mcp_consulta_hash_deterministico(base, grafo):
    ct, _ = base
    explorador.salvar_tema(ct, grafo, "teste")

    async def consultar():
        [resposta] = await server.mcp.call_tool("tema_economico", {"tema_id": TEMA, "data": "2025-06-12"})
        return json.loads(resposta.text)

    primeira = asyncio.run(consultar())
    segunda = asyncio.run(consultar())
    assert primeira["hash"] == segunda["hash"]
    assert primeira["fala"]
    assert set(primeira["blocos"]) == {"mudou", "importa", "investigar", "lacunas"}


def test_html_separa_celulas_de_tabela_na_conferencia(base):
    ct, cp = base
    tabela = b"<html><table><tr><td>Direct Customer A</td><td>12 %</td><td>*</td></tr></table></html>"
    sha = artefatos.registrar(cp, DOC + ".tbl", "sec", tabela, "text/html")
    ev = evidencia.registrar(ct, EvidenciaEntrada(
        fonte="sec", sha256=sha, publicado_em=ATE, as_of=date(2025, 5, 1),
        localizador="Item 7 · tabela", trecho="Direct Customer A 12 %",
    ), cp)
    assert ev.trecho_conferido


def test_aresta_sustentada_por_fato_recebe_confianca_alta_e_fecha_lacuna(base, grafo, entrada):
    ct, cp = base
    fatos.gravar(cp, [{
        "emissor": "sec:0000000001", "conceito": "receita", "valor": 1250, "unidade": "USD",
        "inicio": "2024-01-01", "fim": "2024-12-31", "publicado_em": "2025-02-20",
        "documento": "10-K", "artefato": entrada.sha256, "localizador": "us-gaap:Revenues", "origem": "Revenues",
    }])
    fid = cp.execute("SELECT id FROM fatos").fetchone()["id"]
    fraca = entrada.model_copy(update={"trecho": "Semicondutor Falaz"})
    hip = cadeias.registrar_aresta(ct, ArestaEntrada(origem=BETA, tipo="fornecedor", destino=ALFA,
                                                     evidencias=[fraca]), "teste", cp)
    assert hip["situacao"] == "hipotese"
    ev_fato = EvidenciaEntrada(fonte="sec", fato_id=fid, localizador="fato publicado")
    sust = cadeias.registrar_aresta(ct, ArestaEntrada(origem=BETA, tipo="fornecedor", destino=ALFA,
                                                      evidencias=[ev_fato]), "teste", cp)
    assert sust["situacao"] == "sustentada" and sust["confianca"] == "alta"
    abertas = [l["pergunta"] for l in lacunas.abertas(ct, f"aresta:{sust['aresta']}")]
    assert cadeias.PERGUNTA_RELACAO not in abertas


def test_sementes_agendadas_preservam_arestas_revisadas_e_tema_humano(base, monkeypatch):
    from investir.terminal import carga
    ct, cp = base
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: pytest.fail("semente tentou rede"))
    r = carga.executar(ct, cp, etapas=("sementes",), pasta=DEMO)
    assert r["status"] == "ok"
    arquivos = r["etapas"]["sementes"]["arquivos"]
    assert {a["arquivo"] for a in arquivos} == {"saude.json", "saude-br.json", "gargalos-ia.json"}
    assert sum(a["novas_sustentadas"] for a in arquivos) == 21
    estados = cadeias._estados(ct)
    assert all(a["autor"].startswith("semente:") for a in estados)
    # Rejeição, encerramento e edição explícita são estados de acréscimo,
    # não atualizações da linha original.
    for atual, situacao in zip(estados[:3], ("refutada", "encerrada", "sustentada")):
        ct.execute("""INSERT INTO arestas_estados(aresta,confianca_motivo,situacao,evidencias,publicado_em,
                      registrado_em,autor,nota) VALUES (?,?,?,?,?,?,?,?)""",
                   (atual["id"], "Revisão humana", situacao, json.dumps(atual["evidencias"]),
                    atual["publicado_em"], banco.agora(), "humano", "Nota editorial preservada"))
    ct.commit()
    tema = explorador.temas(ct)[0]
    editado = TemaEconomico.model_validate(tema["conteudo"]).model_copy(update={"mecanismo": "Revisão editorial humana."})
    explorador.salvar_tema(ct, editado, "humano", versao_base=tema["n"])
    antes = cadeias._estados(ct)
    tabelas = ("nos", "nos_apelidos", "arestas", "arestas_estados", "temas_versoes", "evidencias",
               "lacunas", "lacunas_fechamentos", "afirmacoes", "falsificadores")
    cont = {t: ct.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tabelas}
    r = carga.executar(ct, cp, etapas=("sementes",), pasta=DEMO)
    assert r["status"] == "ok"
    assert sum(a["preservadas"] for a in r["etapas"]["sementes"]["arquivos"]) == 21
    assert all(a["novas_sustentadas"] == a["novas_hipoteses"] == 0 for a in r["etapas"]["sementes"]["arquivos"])
    assert cadeias._estados(ct) == antes
    assert explorador.tema(ct, tema["tema"])["autor"] == "humano"
    assert cont == {t: ct.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tabelas}


def test_semente_offline_fixada_ao_manifesto_nao_confunde_recortes_com_coleta(base, monkeypatch):
    from investir.terminal import carga
    ct, cp = base
    # Índice vivo artificial (mais recente) não é a gravação do manifesto.
    manifesto = json.loads((DEMO / "gravacoes/manifesto.json").read_text())
    indice = next(r for r in manifesto if r["tipo"] == "recorte/edgar-indice")
    url = indice["url"]
    sha_vivo = artefatos.registrar(cp, url, "sec", b'{"filings": {"recent": {}}}', "application/json",
                                   coletado_em=datetime.fromisoformat("2099-01-01T00:00:00+00:00"))
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: pytest.fail("semente ou cache tentou rede"))
    r = carga.executar(ct, cp, etapas=("sementes",), pasta=DEMO)
    assert r["status"] == "ok"  # usa hashes do manifesto, não índice vivo artificial
    assert artefatos.obter(cp, url, "sec") == sha_vivo
    # O cache vivo ignora recortes mesmo quando são o artefato mais recente.
    recorte = artefatos.registrar(cp, url, "sec", b'{"recorte": 1}', "recorte/edgar-indice",
                                  coletado_em=datetime.fromisoformat("2100-01-01T00:00:00+00:00"))
    assert recorte != sha_vivo and artefatos.obter(cp, url, "sec") == sha_vivo


def test_falsificadores_execstart_da_unit_com_fixture_sem_rede(base, tmp_path, monkeypatch, capsys):
    from investir.terminal import cli, carga
    import shlex
    ct, _ = base
    m = sqlite3.connect(tmp_path / "mercado.sqlite")
    m.executescript("""CREATE TABLE tecnico (ticker TEXT, data TEXT, fechamento REAL);
        INSERT INTO tecnico VALUES ('FICT3','2025-06-11',22);""")
    m.close()
    id_f = falsificadores.registrar(ct, Falsificador(sujeito="tema:fixture", descricao="Preço abaixo de 25",
        ticker="FICT3", medida={"metrica": "tecnico:fechamento", "operador": "<", "limiar": 25},
        checar_ate=ATE), "fixture")
    unit = DEMO.parents[1] / "deploy/investir-terminal-falsificadores.service"
    execstart = next(l.split("=", 1)[1] for l in unit.read_text().splitlines() if l.startswith("ExecStart="))
    monkeypatch.setattr(sys, "argv", shlex.split(execstart))
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: pytest.fail("falsificadores tentaram acessar rede"))
    cli.main()
    r = json.loads(capsys.readouterr().out)
    assert r["status"] == "ok"
    assert r["etapas"]["falsificadores"]["checados"] == r["etapas"]["falsificadores"]["cumpriram"] == 1
    check = ct.execute("SELECT * FROM falsificadores_checagens WHERE falsificador=?", (id_f,)).fetchone()
    assert check["valor"] == 22 and check["cumpriu"] == 1
    assert carga.situacao(ct)["ultima_checagem"]["id"] == r["id"]
    cli.main()
    r = json.loads(capsys.readouterr().out)
    assert r["etapas"]["falsificadores"]["checados"] == 0
    assert ct.execute("SELECT COUNT(*) FROM falsificadores_checagens").fetchone()[0] == 1


def test_falsificadores_checar_aceita_gestora_peso_yyyymm_e_data_invalida(base, tmp_path):
    """gestora:peso devolve período AAAAMM (CVM CDA); a checagem agendada não pode falhar com ValueError."""
    from contextlib import closing
    from investir.radar import base as rbase

    ct, _ = base
    with closing(rbase.abrir()) as r:
        r.execute("INSERT INTO carteiras VALUES ('cda:G1','202505','FICT3','Ficticia',100,1000,0.08)")
        r.execute("INSERT INTO carteiras VALUES ('cda:G2','2025-05','FICT3','Ficticia',100,1000,0.03)")
        r.execute("INSERT INTO carteiras VALUES ('cda:G3','invalida','FICT3','Ficticia',100,1000,0.02)")
        r.commit()
    id_g1 = falsificadores.registrar(ct, Falsificador(
        sujeito="tema:fixture", descricao="Peso de G1 abaixo de 5%", ticker="FICT3",
        medida={"metrica": "gestora:peso", "operador": "<", "limiar": 0.05, "parametro": "G1"},
        checar_ate=ATE,
    ), "fixture")
    id_g2 = falsificadores.registrar(ct, Falsificador(
        sujeito="tema:fixture", descricao="Peso de G2 abaixo de 5%", ticker="FICT3",
        medida={"metrica": "gestora:peso", "operador": "<", "limiar": 0.05, "parametro": "G2"},
        checar_ate=ATE,
    ), "fixture")
    id_g3 = falsificadores.registrar(ct, Falsificador(
        sujeito="tema:fixture", descricao="Peso de G3 abaixo de 5%", ticker="FICT3",
        medida={"metrica": "gestora:peso", "operador": "<", "limiar": 0.05, "parametro": "G3"},
        checar_ate=ATE,
    ), "fixture")
    res = {r["falsificador"]: r for r in falsificadores.checar(ct, hoje=ATE)}
    assert res[id_g1]["valor"] == pytest.approx(0.08) and res[id_g1]["cumpriu"] is False
    assert res[id_g2]["valor"] == pytest.approx(0.03) and res[id_g2]["cumpriu"] is True
    assert res[id_g3]["valor"] is None and res[id_g3]["cumpriu"] is None
