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


# ------------------------------------------------------------------ documentos oficiais (issue #197)
_PROIBIDOS_DOC = ("ordem", "order", "comprar", "vender", "buy", "sell", "trade", "executar", "enviar",
                  "transferir", "pagar", "aplicar", "resgatar", "operar")
_FRASE_DOC = "FORNECEDORES-CRITICOS-XYZ"
_SENTINELA_DOC = "SENTINELA-99-BILHOES"
_SENTINELA_ADUL = "SENTINELA_ADULTERADA_NAO_EXIBIR"

_TEXTO_DFP_V1 = """[página 1]
4. Fatores de Risco
A companhia esta exposta a variacao cambial.

[página 2]
Projecoes e Estimativas
Para 2026, a companhia projeta receita liquida de R$ 4,0 bilhoes.
"""

_TEXTO_DFP_V2 = f"""[página 1]
4. Fatores de Risco
A companhia esta exposta a variacao cambial e concentracao de {_FRASE_DOC}.

[página 2]
Projecoes e Estimativas
Para 2026, a companhia projeta receita liquida de R$ 4,5 bilhoes.
"""

_TEXTO_MISTO_ANUAL = """[página 1]
4. Fatores de Risco
Risco anual estavel da companhia, sem numero novo.
"""

_TEXTO_MISTO_TRI = f"""[página 1]
4. Fatores de Risco
Risco trimestral com {_SENTINELA_DOC} que nao pode ser exibido.
"""


def _arquivos(raiz: Path) -> dict[str, bytes]:
    if not raiz.exists():
        return {}
    return {str(p.relative_to(raiz)): p.read_bytes() for p in sorted(raiz.rglob("*")) if p.is_file()}


def _run_pesquisa(argv, capsys):
    from investir.pesquisa import cli as pcli

    capsys.readouterr()
    rc = pcli.main(argv)
    out = capsys.readouterr().out
    return rc, out


def _run_terminal(argv, capsys):
    from investir.terminal import cli

    capsys.readouterr()
    monkey_argv = ["investir-terminal", *argv]
    antigo = sys.argv
    sys.argv = monkey_argv
    try:
        rc = cli.main()
    finally:
        sys.argv = antigo
    out = capsys.readouterr().out
    return rc, out


def test_cli_pesquisa_documentos_registrar_versoes_e_diff(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    monkeypatch.setenv("INVESTIR_HOME", str(home))
    fontes = tmp_path / "fontes"
    fontes.mkdir()
    (fontes / "dfp-v1.txt").write_text(_TEXTO_DFP_V1, encoding="utf-8")
    (fontes / "dfp-v2.txt").write_text(_TEXTO_DFP_V2, encoding="utf-8")
    (fontes / "misto-anual.txt").write_text(_TEXTO_MISTO_ANUAL, encoding="utf-8")
    (fontes / "misto-tri.txt").write_text(_TEXTO_MISTO_TRI, encoding="utf-8")

    rc, out = _run_pesquisa([
        "documentos", "registrar", "--emissor", "cvm:5410", "--documento", "DFP-2025", "--tipo", "DFP",
        "--arquivo", str(tmp_path / "nao-existe.txt"), "--url", "https://exemplo.test/ausente",
        "--publicado-em", "2026-03-15", "--periodo-fim", "2025-12-31", "--periodo-tipo", "anual",
    ], capsys)
    assert rc == 1
    assert json.loads(out)["status"] == "entrada_invalida"
    assert not (home / "pesquisa").exists()

    rc, out = _run_pesquisa(["documentos", "versoes", "WEGE3", "--json"], capsys)
    assert rc == 0 and json.loads(out)["lacunas"][0]["codigo"] == "base_ausente"
    rc, out = _run_pesquisa(["documentos", "diff", "WEGE3", "--json"], capsys)
    assert rc == 0 and json.loads(out)["status"] == "base_ausente" and "Nada foi criado" in out
    assert not (home / "pesquisa").exists()

    def registrar(arquivo, documento, tipo, publicado, inicio, fim, periodo, titulo="DFP"):
        return _run_pesquisa([
            "documentos", "registrar", "WEGE3", "--documento", documento, "--tipo", tipo,
            "--arquivo", str(arquivo), "--url", f"https://exemplo.test/{arquivo.name}",
            "--publicado-em", publicado, "--periodo-inicio", inicio, "--periodo-fim", fim,
            "--periodo-tipo", periodo, "--titulo", titulo,
        ], capsys)

    rc, out = registrar(fontes / "dfp-v1.txt", "DFP-2025", "DFP", "2026-03-15", "2024-01-01", "2024-12-31", "anual")
    assert rc == 0
    reg1 = json.loads(out)
    assert set(reg1) >= {"id", "versao", "artefato_sha256", "publicado_em", "secoes_count"}
    assert reg1["versao"] == 1 and reg1["publicado_em"] == "2026-03-15"
    assert len(reg1["artefato_sha256"]) == 64 and reg1["secoes_count"] >= 1

    rc, out = registrar(fontes / "dfp-v2.txt", "DFP-2025", "DFP", "2026-06-20", "2025-01-01", "2025-12-31", "anual",
                        "DFP 2025")
    assert rc == 0 and json.loads(out)["versao"] == 2
    rc, out = registrar(fontes / "misto-anual.txt", "MISTO-PERIOD", "DFP", "2026-02-01", "2024-01-01", "2024-12-31",
                        "anual", "Misto anual")
    assert rc == 0
    rc, out = registrar(fontes / "misto-tri.txt", "MISTO-PERIOD", "ITR", "2026-04-30", "2026-01-01", "2026-03-31",
                        "trimestral", "Misto trimestral")
    assert rc == 0

    pesquisa_dir = home / "pesquisa"
    fora = [p for p in home.rglob("*") if p.is_file() and "pesquisa" not in p.relative_to(home).parts]
    assert fora == []
    assert (pesquisa_dir / "pesquisa.sqlite").is_file()

    rc, out = _run_pesquisa(["documentos", "versoes", "WEGE3", "--json"], capsys)
    assert rc == 0
    lista = json.loads(out)
    assert lista["emissor"] == "cvm:5410" and lista["modo"] == "deterministico" and lista["chamadas_modelo"] == 0
    assert {v["documento"] for v in lista["versoes"]} == {"DFP-2025", "MISTO-PERIOD"}
    for v in lista["versoes"]:
        assert {"versao", "documento", "publicado_em", "periodo", "artefato_sha256"} <= set(v)
        assert set(v["periodo"]) == {"inicio", "fim", "tipo"}

    rc, out = _run_pesquisa(["documentos", "versoes", "cvm:5410", "--documento", "DFP-2025"], capsys)
    assert rc == 0 and "v1 DFP-2025" in out and "v2 DFP-2025" in out and reg1["artefato_sha256"] in out

    rc, out = _run_pesquisa(["documentos", "diff", "WEGE3", "--documento", "DFP-2025", "--json"], capsys)
    assert rc == 0
    diff = json.loads(out)
    assert diff["compativel"] is True and diff["modo"] == "deterministico" and diff["chamadas_modelo"] == 0
    assert len(diff["diff_hash"]) == 64
    assert any(_FRASE_DOC in json.dumps(s, ensure_ascii=False) for s in diff["secoes_alteradas"])
    prova = next(p for s in diff["secoes_alteradas"] for p in s["provas"] if p.get("trecho") and _FRASE_DOC in p["trecho"])
    assert prova["artefato_sha256"] and prova["secao_id"] and prova["pagina"] == 1
    assert prova["localizador"] and prova["periodo"]["fim"] == "2025-12-31"
    rc2, out2 = _run_pesquisa(["documentos", "diff", "WEGE3", "--documento", "DFP-2025", "--anterior", "v1",
                               "--atual", "v2", "--json"], capsys)
    assert rc2 == 0 and json.loads(out2)["diff_hash"] == diff["diff_hash"]

    rc, out = _run_pesquisa(["documentos", "diff", "WEGE3", "--documento", "DFP-2025"], capsys)
    assert rc == 0 and "Compatível: sim" in out and _FRASE_DOC in out and "página=1" in out

    rc, out = _run_pesquisa(["documentos", "diff", "WEGE3", "--documento", "MISTO-PERIOD", "--json"], capsys)
    assert rc == 0
    inc = json.loads(out)
    assert inc["compativel"] is False and inc["status"] == "periodo_incompativel"
    assert inc["secoes_alteradas"] == [] and _SENTINELA_DOC not in out
    assert any(l.get("codigo") for l in inc["lacunas"])

    rc, out = _run_pesquisa(["documentos", "diff", "WEGE3", "--documento", "DFP-2025", "--anterior", "v9",
                             "--atual", "v2", "--json"], capsys)
    assert rc == 1 and json.loads(out)["status"] == "versao_inexistente"

    rc, out = _run_pesquisa(["documentos", "diff", "WEGE3", "--documento", "DFP-2025", "--anterior", "v1",
                             "--atual", "v2", "--em", "2026-03-16", "--json"], capsys)
    assert rc == 1
    corte = json.loads(out)
    assert corte["status"] == "versao_fora_do_corte" and _FRASE_DOC not in out

    rc, out = _run_pesquisa(["documentos", "diff", "WEGE3", "--documento", "DFP-2025", "--max-secoes", "0", "--json"],
                            capsys)
    assert rc == 0
    teto = json.loads(out)
    assert teto["secoes_nao_lidas"] and teto["secoes_alteradas"] == []

    rc, out = _run_pesquisa(["documentos", "versoes", "ZZZZ9", "--json"], capsys)
    assert rc == 1 and "ZZZZ9" in out


def test_cli_terminal_documentos_nao_cria_nem_altera_pesquisa(tmp_path, monkeypatch, capsys):
    from investir.pesquisa import banco as pbanco
    from investir.pesquisa import documentos as docs

    home = tmp_path / "home"
    monkeypatch.setenv("INVESTIR_HOME", str(home))
    vazio = tmp_path / "vazio"
    monkeypatch.setenv("INVESTIR_HOME", str(vazio))
    rc, out = _run_terminal(["documentos", "versoes", "WEGE3", "--json"], capsys)
    assert rc == 0
    assert json.loads(out)["lacunas"][0]["codigo"] == "base_ausente"
    assert "Nada foi criado" in out
    rc, out = _run_terminal(["documentos", "diff", "WEGE3"], capsys)
    assert rc == 0 and "base_ausente" in out and not vazio.exists()

    monkeypatch.setenv("INVESTIR_HOME", str(home))
    with pbanco.conectar() as c:
        v1 = docs.registrar_versao(
            c, emissor="cvm:5410", documento="DFP-2025", documento_tipo="DFP",
            conteudo=_TEXTO_DFP_V1.encode(), url="https://exemplo.test/dfp-v1",
            publicado_em="2026-03-15", periodo_inicio="2024-01-01", periodo_fim="2024-12-31", periodo_tipo="anual",
            titulo="DFP v1",
        )
        v2 = docs.registrar_versao(
            c, emissor="cvm:5410", documento="DFP-2025", documento_tipo="DFP",
            conteudo=_TEXTO_DFP_V2.encode(), url="https://exemplo.test/dfp-v2",
            publicado_em="2026-06-20", periodo_inicio="2025-01-01", periodo_fim="2025-12-31", periodo_tipo="anual",
            titulo="DFP v2",
        )
    sqlite = home / "pesquisa" / "pesquisa.sqlite"
    antes = sqlite.read_bytes()
    arvore = _arquivos(home / "pesquisa")

    rc, out = _run_terminal(["documentos", "versoes", "WEGE3", "--documento", "DFP-2025", "--json"], capsys)
    assert rc == 0
    lista = json.loads(out)
    assert [v["versao"] for v in lista["versoes"]] == [1, 2]
    assert lista["versoes"][1]["artefato_sha256"] == v2.artefato_sha256

    rc, out = _run_terminal(["documentos", "diff", "cvm:5410", "--documento", "DFP-2025", "--json"], capsys)
    assert rc == 0
    diff = json.loads(out)
    assert diff["compativel"] is True and len(diff["diff_hash"]) == 64 and _FRASE_DOC in out
    assert sqlite.read_bytes() == antes and _arquivos(home / "pesquisa") == arvore

    rc, out = _run_terminal(["documentos", "diff", "WEGE3", "--anterior", "v9", "--atual", "1", "--json"], capsys)
    assert rc == 1 and json.loads(out)["status"] == "versao_inexistente"
    rc, out = _run_terminal(["documentos", "versoes", "ZZZZ9", "--json"], capsys)
    assert rc == 1 and json.loads(out)["status"] == "emissor_desconhecido"
    assert sqlite.read_bytes() == antes and _arquivos(home / "pesquisa") == arvore

    bruto = home / "pesquisa" / "brutos" / v2.artefato_sha256[:2] / v2.artefato_sha256
    bruto.write_bytes(f"{_SENTINELA_ADUL}\n".encode())
    rc, out = _run_terminal(["documentos", "diff", "WEGE3", "--documento", "DFP-2025", "--anterior", v1.id,
                             "--atual", v2.id, "--json"], capsys)
    assert rc == 0
    recusa = json.loads(out)
    assert recusa["compativel"] is False and recusa["status"] == "artefato_invalido"
    assert recusa["secoes_alteradas"] == [] and _SENTINELA_ADUL not in out and "adulterado" in out
    assert sqlite.read_bytes() == antes


def test_mcp_documentos_somente_leitura_sem_verbo_de_execucao(tmp_path, monkeypatch):
    from investir.pesquisa import banco as pbanco
    from investir.pesquisa import documentos as docs
    from investir.pesquisa.ferramentas import pesquisa_diff_documentos, pesquisa_documentos_versoes

    nomes = {"pesquisa_documentos_versoes", "pesquisa_diff_documentos"}
    tools = [t for t in asyncio.run(server.mcp.list_tools()) if t.name in nomes]
    assert {t.name for t in tools} == nomes
    assert all(t.annotations.readOnlyHint and not t.annotations.openWorldHint for t in tools)
    for t in tools:
        texto = f"{t.name} {t.description or ''}".lower()
        assert not any(p in texto for p in _PROIBIDOS_DOC), texto

    ausente = tmp_path / "ausente"
    monkeypatch.setenv("INVESTIR_HOME", str(ausente))

    async def chamar(nome, **kw):
        r = await server.mcp.call_tool(nome, kw)
        return json.loads(r[0][0].text) if isinstance(r, tuple) else json.loads(r[0].text)

    lista = asyncio.run(chamar("pesquisa_documentos_versoes", emissor_ou_ticker="WEGE3"))
    diff = asyncio.run(chamar("pesquisa_diff_documentos", emissor_ou_ticker="WEGE3"))
    assert lista["lacunas"][0]["codigo"] == "base_ausente" and lista["versoes"] == []
    assert diff["status"] == "base_ausente" and diff["modo"] == "deterministico" and diff["chamadas_modelo"] == 0
    assert not ausente.exists()
    direto = pesquisa_documentos_versoes("cvm:5410")
    assert direto["lacunas"][0]["codigo"] == "base_ausente" and not ausente.exists()
    assert pesquisa_diff_documentos("cvm:5410")["status"] == "base_ausente"

    home = tmp_path / "home"
    monkeypatch.setenv("INVESTIR_HOME", str(home))
    with pbanco.conectar() as c:
        docs.registrar_versao(
            c, emissor="cvm:5410", documento="DFP-2025", documento_tipo="DFP",
            conteudo=_TEXTO_DFP_V1.encode(), url="https://exemplo.test/dfp-v1",
            publicado_em="2026-03-15", periodo_inicio="2024-01-01", periodo_fim="2024-12-31", periodo_tipo="anual",
        )
        docs.registrar_versao(
            c, emissor="cvm:5410", documento="DFP-2025", documento_tipo="DFP",
            conteudo=_TEXTO_DFP_V2.encode(), url="https://exemplo.test/dfp-v2",
            publicado_em="2026-06-20", periodo_inicio="2025-01-01", periodo_fim="2025-12-31", periodo_tipo="anual",
        )
        docs.registrar_versao(
            c, emissor="cvm:5410", documento="MISTO-PERIOD", documento_tipo="DFP",
            conteudo=_TEXTO_MISTO_ANUAL.encode(), url="https://exemplo.test/misto-a",
            publicado_em="2026-02-01", periodo_inicio="2024-01-01", periodo_fim="2024-12-31", periodo_tipo="anual",
        )
        docs.registrar_versao(
            c, emissor="cvm:5410", documento="MISTO-PERIOD", documento_tipo="ITR",
            conteudo=_TEXTO_MISTO_TRI.encode(), url="https://exemplo.test/misto-t",
            publicado_em="2026-04-30", periodo_inicio="2026-01-01", periodo_fim="2026-03-31", periodo_tipo="trimestral",
        )
    antes = (home / "pesquisa" / "pesquisa.sqlite").read_bytes()
    arvore = _arquivos(home / "pesquisa")
    diff = asyncio.run(chamar(
        "pesquisa_diff_documentos", emissor_ou_ticker="WEGE3", documento="DFP-2025",
        versao_anterior="v1", versao_atual="v2",
    ))
    assert diff["compativel"] is True and diff["modo"] == "deterministico" and len(diff["diff_hash"]) == 64
    assert _FRASE_DOC in json.dumps(diff["secoes_alteradas"], ensure_ascii=False)
    assert "mudancas_materiais" in diff and "guidance_comparacoes" in diff and "recusas" in diff
    inc = pesquisa_diff_documentos("cvm:5410", documento="MISTO-PERIOD")
    assert inc["compativel"] is False and inc["status"] == "periodo_incompativel"
    assert _SENTINELA_DOC not in json.dumps(inc, ensure_ascii=False)
    assert (home / "pesquisa" / "pesquisa.sqlite").read_bytes() == antes
    assert _arquivos(home / "pesquisa") == arvore


def _sem_ordem_voz(payload: dict) -> None:
    import re as _re
    texto = json.dumps(payload, ensure_ascii=False).lower()
    texto = texto.replace("não é recomendação", "")
    assert not _re.search(r"\b(compre|comprar|venda|vender|recomendamos|ordem de compra)\b", texto)


def _gravar_investigacao(ct, inv: int, conteudo: dict) -> None:
    ct.execute(
        "INSERT INTO investigacoes VALUES (?,?,?,?,?,?)",
        (inv, f"h{inv}", "Recorte de teste", "{}", "2026-12-01T00:00:00+00:00", "v1"),
    )
    ct.execute(
        "INSERT INTO resultados VALUES (?,?,?,?)",
        (inv, "2026-12-01T00:00:00+00:00", json.dumps(conteudo, ensure_ascii=False), f"r{inv}"),
    )
    ct.commit()


def test_resumo_para_voz_catalisadores_confirmado_inferido_lacuna_e_escopo(base, entrada):
    """Briefing compartilhado: estado, data, fonte e lacuna, no escopo da investigação."""
    from datetime import timedelta

    from investir.gestoras.catalisadores import banco as gcal
    from investir.gestoras.catalisadores import modelo
    from investir.terminal import investigacoes

    ct, cp = base
    hoje = date.today()
    blocos = {"o_que_mudou", "por_que_importa", "o_que_investigar", "lacunas"}

    vazio = investigacoes.resumo_para_voz(ct, None, "2000-01-01")
    assert set(vazio["blocos"]) == blocos
    assert vazio["catalisadores"]["situacao"] == "tabelas_ausentes"
    assert vazio["catalisadores"]["eventos"] == []
    assert len(vazio["fala"]) <= 400 and vazio["fala"].endswith("Não é recomendação.")
    assert "calendário ainda não preparado" in vazio["fala"]
    _sem_ordem_voz(vazio)

    ausente = investigacoes.resumo_para_voz(ct, 99)
    assert ausente == {"id": 99, "fala": ausente["fala"]} and "99" in ausente["fala"]

    def prova(fonte, trecho, url):
        sha = artefatos.registrar(cp, url, fonte, trecho.encode(), "text/plain")
        ev = evidencia.registrar(ct, entrada.model_copy(update={
            "fonte": fonte, "sha256": sha, "trecho": trecho, "ancora": None,
            "publicado_em": date(2026, 11, 1), "as_of": date(2026, 11, 1),
        }), cp)
        assert ev.trecho_conferido
        return ev.id

    dia_conf = hoje + timedelta(days=30)
    dia_inf = hoje + timedelta(days=50)
    dia_sec = hoje + timedelta(days=80)
    # Confirmação exige o dia escrito no trecho oficial ("em trinta dias" não sustenta data).
    ev_cvm = prova("cvm", f"AGO em {dia_conf:%d/%m/%Y}.", "https://dados.cvm.gov.br/doc/voz-cvm.txt")
    ev_sec = prova("sec", f"Form 10-K on {dia_sec.isoformat()}.",
                   "https://www.sec.gov/Archives/edgar/data/789019/voz-sec.txt")
    dia_macro = hoje + timedelta(days=110)
    dia_venc = hoje - timedelta(days=40)
    gcal.registrar(ct, modelo.Catalisador(
        sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="assembleia", descricao="AGO da tese",
        data_inicio=dia_conf, data_fim=dia_conf, precisao="dia", origem="ipe",
    ), "confirmado", ev_cvm, "teste")
    gcal.registrar(ct, modelo.Catalisador(
        sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="checagem", descricao="Prazo do falsificador",
        data_inicio=dia_inf, data_fim=dia_inf, precisao="dia", origem="falsificador",
        regra="checar_ate:oficina:1:revisao",
    ), "inferido", None, "teste")
    gcal.registrar(ct, modelo.Catalisador(
        sujeito="empresa:sec:0000789019", ticker="MSFT", tipo="resultado", descricao="10-K da SEC",
        data_inicio=dia_sec, data_fim=dia_sec, precisao="dia", origem="sec",
    ), "confirmado", ev_sec, "teste")
    gcal.registrar(ct, modelo.Catalisador(
        sujeito="macro:copom", tipo="macro", descricao="Decisão isolada do Copom",
        data_inicio=dia_macro, data_fim=dia_macro, precisao="dia", origem="setorial",
        regra="prazo_regulatorio:copom",
    ), "inferido", None, "teste")
    gcal.registrar(ct, modelo.Catalisador(
        sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado", descricao="ITR vencido sem prova",
        data_inicio=dia_venc, data_fim=dia_venc, precisao="dia", origem="ipe",
        regra="prazo_regulatorio:cvm_80",
    ), "inferido", None, "teste")
    ct.commit()

    voz = investigacoes.resumo_para_voz(ct, None, "2000-01-01")
    assert set(voz["blocos"]) == blocos
    assert len(voz["fala"]) <= 400 and voz["fala"].endswith("Não é recomendação.")
    cat = voz["catalisadores"]
    assert cat["situacao"] in ("ok", "parcial")
    fontes = {ev["fonte"] for ev in cat["eventos"]}
    estados = {ev["estado"] for ev in cat["eventos"]}
    sujeitos = {ev["sujeito"] for ev in cat["eventos"]}
    assert "CVM IPE" in fontes and "SEC EDGAR" in fontes and "prazo de falsificador" in fontes
    assert "Confirmado" in estados and "Inferido" in estados
    assert "WEGE3" in sujeitos and "MSFT" in sujeitos and "macro:copom" in sujeitos
    assert "ITR vencido sem prova" not in json.dumps(cat["eventos"], ensure_ascii=False)
    assert any("sem confirmação" in lac["mensagem"] for lac in cat["lacunas"])
    assert "Confirmado" in voz["fala"] and "Inferido" in voz["fala"] and "CVM IPE" in voz["fala"]
    assert modelo.formatar_intervalo(dia_conf, dia_conf, "dia") in voz["fala"]
    _sem_ordem_voz(voz)

    _gravar_investigacao(ct, 7, {
        "conclusao": "triagem_fechada",
        "candidatos": [{"ticker": "WEGE3", "id": "cvm:5410", "motivos": [{"detalhe": "receita do piloto"}]}],
        "lacunas": [{"pergunta": "Falta o prazo do falsificador de margem."}],
    })
    recorte = investigacoes.resumo_para_voz(ct, 7)
    assert set(recorte["blocos"]) == blocos and recorte["id"] == 7
    assert len(recorte["fala"]) <= 400 and recorte["fala"].endswith("Não é recomendação.")
    sujeitos_inv = {ev["sujeito"] for ev in recorte["catalisadores"]["eventos"]}
    assert "WEGE3" in sujeitos_inv and "MSFT" not in sujeitos_inv and "macro:copom" not in sujeitos_inv
    assert "10-K da SEC" not in recorte["fala"] and "Decisão isolada do Copom" not in recorte["fala"]
    _sem_ordem_voz(recorte)

    _gravar_investigacao(ct, 8, {
        "conclusao": "sem_candidatos",
        "candidatos": [],
        "lacunas": [{"pergunta": "Nenhum emissor no recorte."}],
    })
    fora = investigacoes.resumo_para_voz(ct, 8)
    assert fora["catalisadores"]["situacao"] == "sem_escopo"
    assert fora["catalisadores"]["eventos"] == []
    assert "AGO da tese" not in fora["fala"] and "MSFT" not in fora["fala"] and "WEGE3" not in fora["fala"]
    assert "nada fora desse escopo" in fora["fala"]
    _sem_ordem_voz(fora)

    async def _mcp():
        r = await server.mcp.call_tool("resumo_para_voz", {"desde": "2000-01-01"})
        bruto = r[0][0].text if isinstance(r, tuple) else r[0].text
        return json.loads(bruto)

    via_mcp = asyncio.run(_mcp())
    assert set(via_mcp["blocos"]) == blocos
    assert via_mcp["catalisadores"]["situacao"] == voz["catalisadores"]["situacao"]
    assert any(ev["fonte"] == "SEC EDGAR" and ev["estado"] == "Confirmado" for ev in via_mcp["catalisadores"]["eventos"])
    assert len(via_mcp["fala"]) <= 400

    ct.execute("DROP TABLE gc_estados")
    ct.commit()
    quebrado = investigacoes.resumo_para_voz(ct, None, "2000-01-01")
    assert set(quebrado["blocos"]) == blocos
    assert quebrado["catalisadores"]["situacao"] == "ilegivel"
    assert quebrado["catalisadores"]["eventos"] == []
    assert "ilegível" in quebrado["fala"] and len(quebrado["fala"]) <= 400
    assert quebrado["blocos"]["o_que_mudou"]
    _sem_ordem_voz(quebrado)


def test_resumo_para_voz_corte_de_400_preserva_lacuna_de_fonte_e_aviso(base, entrada):
    """Blocos longos não derrubam a lacuna do calendário, o primeiro evento nem "Não é recomendação."."""
    from datetime import timedelta

    from investir.gestoras.catalisadores import banco as gcal
    from investir.gestoras.catalisadores import modelo
    from investir.terminal import investigacoes

    ct, cp = base
    hoje = date.today()
    dia_conf = hoje + timedelta(days=30)
    trecho_ago = f"AGO em {dia_conf:%d/%m/%Y}."
    sha = artefatos.registrar(cp, "https://dados.cvm.gov.br/doc/voz-longa.txt", "cvm",
                              trecho_ago.encode(), "text/plain")
    ev = evidencia.registrar(ct, entrada.model_copy(update={
        "fonte": "cvm", "sha256": sha, "trecho": trecho_ago, "ancora": None,
        "publicado_em": date(2026, 11, 1), "as_of": date(2026, 11, 1),
    }), cp)
    dia_inf = hoje + timedelta(days=45)
    dia_venc = hoje - timedelta(days=20)
    gcal.registrar(ct, modelo.Catalisador(
        sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="assembleia", descricao="AGO com descrição extensa " * 4,
        data_inicio=dia_conf, data_fim=dia_conf, precisao="dia", origem="ipe",
    ), "confirmado", ev.id, "teste")
    gcal.registrar(ct, modelo.Catalisador(
        sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="checagem", descricao="Prazo do falsificador",
        data_inicio=dia_inf, data_fim=dia_inf, precisao="dia", origem="falsificador",
        regra="checar_ate:oficina:1:revisao",
    ), "inferido", None, "teste")
    gcal.registrar(ct, modelo.Catalisador(
        sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado", descricao="ITR vencido sem prova",
        data_inicio=dia_venc, data_fim=dia_venc, precisao="dia", origem="ipe",
        regra="prazo_regulatorio:cvm_80",
    ), "inferido", None, "teste")
    ct.commit()

    longo = "receita recorrente do piloto setorial com margem em expansão e base instalada crescente " * 3
    _gravar_investigacao(ct, 9, {
        "conclusao": "triagem_fechada_com_ressalvas_extensas",
        "candidatos": [
            {"ticker": t, "id": "cvm:5410", "motivos": [{"detalhe": longo}]}
            for t in ("WEGE3", "WEGE3F", "WEGX3", "WEGY3")
        ],
        "lacunas": [{"pergunta": "Falta a DFP auditada mais recente para fechar a margem do piloto setorial?"}],
    })
    voz = investigacoes.resumo_para_voz(ct, 9)
    fala = voz["fala"]
    assert len(fala) <= 400 and fala.endswith(" Não é recomendação.")
    assert "Lacuna do calendário: 1 prazo(s) vencido(s), sem confirmação." in fala
    assert "Lacuna: Falta a DFP auditada" in fala
    assert f"Confirmado {modelo.formatar_intervalo(dia_conf, dia_conf, 'dia')} (CVM IPE, WEGE3)" in fala
    assert any("sem confirmação" in lac["mensagem"] for lac in voz["catalisadores"]["lacunas"])
    assert {e["estado"] for e in voz["catalisadores"]["eventos"]} >= {"Confirmado", "Inferido"}
    _sem_ordem_voz(voz)


# ------------------------------------------------------------------ issue 235 (REQ-3): CLI, voz e MCP sobre o calendário corrigido
def test_cli_e_voz_herdam_reconvocacao_prova_por_evento_e_inferido(base, capsys, monkeypatch):
    """Mesmo cenário nas duas superfícies: reconvocado = Confirmado; dia de outro evento não confirma."""
    from datetime import timedelta

    from investir.gestoras import cli as gcli
    from investir.gestoras.catalisadores import banco as gcal
    from investir.gestoras.catalisadores import modelo
    from investir.terminal import investigacoes

    ct, cp = base
    hoje = date.today()
    dia = hoje + timedelta(days=30)
    dia_inf = hoje + timedelta(days=50)
    br = f"{dia:%d/%m/%Y}"

    def prova(trecho, publicado):
        url = f"https://dados.cvm.gov.br/doc/r235-{abs(hash(trecho))}.txt"
        sha = artefatos.registrar(cp, url, "cvm", trecho.encode(), "text/plain")
        return evidencia.registrar(ct, entrada_cvm(sha, trecho, publicado), cp).id

    def entrada_cvm(sha, trecho, publicado):
        return EvidenciaEntrada(fonte="cvm", sha256=sha, localizador="p. 1",
                                publicado_em=publicado, as_of=publicado, trecho=trecho)

    chave = "ev:empresa:cvm:5410:assembleia:age:aumento-capital-social"
    age = modelo.Catalisador(
        sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="assembleia",
        descricao="AGE Aumento de Capital Social", data_inicio=dia, data_fim=dia,
        precisao="dia", origem="ipe", ref="ipe-cal:AGE-235",
    )
    p0, p1, p2 = hoje - timedelta(days=30), hoje - timedelta(days=20), hoje - timedelta(days=10)
    r0 = gcal.registrar_revisao(
        ct, age, estado="confirmado", evidencia=prova(f"AGE Aumento de Capital Social convocada para {br}", p0),
        autor="teste", evento_chave=chave, publicado_em=p0, versao_fonte="1")
    gcal.registrar_revisao(
        ct, None, estado="invalidado", evidencia=prova("Cancelamento da AGE Aumento de Capital Social", p1),
        autor="teste", evento_chave=chave, publicado_em=p1, versao_fonte="2", sinal_revisao="cancelamento")
    r2 = gcal.registrar_revisao(
        ct, age, estado="confirmado", evidencia=prova(f"AGE Aumento de Capital Social reconvocada para {br}", p2),
        autor="teste", evento_chave=chave, publicado_em=p2, versao_fonte="3")
    id_rec, id_orig = r2["id"], r0["id"]
    assert id_rec != id_orig

    # Legado/importado: "Confirmado" cuja evidência escreve o dia de OUTRO evento do mesmo emissor.
    ev_ago = prova(f"AGO 2026 marcada para {br}", p2)
    ct.execute(
        """INSERT INTO gc_catalisadores (id, sujeito, ticker, tipo, descricao, data_inicio, data_fim,
           precisao, origem, regra, evidencia, impacto, medida, substitui, autor, registrado_em)
           VALUES ('k235235235235235','empresa:cvm:5410','WEGE3','resultado','Divulgação de Resultados 3T26 legada',
           ?,?,'dia','ipe','',?, '', NULL, NULL,'teste','2026-01-01T00:00:00+00:00')""",
        (dia.isoformat(), dia.isoformat(), ev_ago))
    ct.execute("INSERT INTO gc_estados (catalisador, ts, estado, evidencia, nota, autor) VALUES (?,?,?,?,?,?)",
               ("k235235235235235", "2026-01-01T00:00:00+00:00", "confirmado", ev_ago, "", "teste"))
    gcal.registrar(ct, modelo.Catalisador(
        sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="checagem", descricao="Prazo do falsificador de margem",
        data_inicio=dia_inf, data_fim=dia_inf, precisao="dia", origem="falsificador",
        regra="checar_ate:oficina:1:revisao"), "inferido", None, "teste")
    ct.commit()

    # --- CLI: proximos ---
    assert gcli.main(["catalisadores", "proximos", "--hoje", hoje.isoformat()]) == 0
    prox = json.loads(capsys.readouterr().out)
    ids = [e["id"] for e in prox["eventos"]]
    assert id_rec in ids and id_orig not in ids and "k235235235235235" not in ids
    por_id = {e["id"]: e for e in prox["eventos"]}
    assert por_id[id_rec]["estado"] == "confirmado"
    inferidos = [e for e in prox["eventos"] if e["estado"] == "inferido"]
    assert len(inferidos) == 1 and inferidos[0]["id"] != id_rec
    assert "Divulgação de Resultados 3T26 legada" not in json.dumps(prox, ensure_ascii=False)

    # --- CLI: ver (histórico preserva o cancelamento; legado sem prova não é Confirmado) ---
    assert gcli.main(["catalisadores", "ver", id_rec]) == 0
    det = json.loads(capsys.readouterr().out)
    assert det["estado"] == "confirmado"
    assert any(r["tipo_transicao"] == "cancelamento" for r in det["historico_revisoes"])
    assert gcli.main(["catalisadores", "ver", "k235235235235235"]) == 0
    leg = json.loads(capsys.readouterr().out)
    assert leg.get("status_exibicao") != "Confirmado" and leg.get("confirmacao_sem_prova") is True

    # --- voz: mesmo cenário, mesmo recorte ---
    voz = investigacoes.resumo_para_voz(ct, None, "2000-01-01")
    ev_voz = voz["catalisadores"]["eventos"]
    assert len(voz["fala"]) <= 400 and voz["fala"].endswith("Não é recomendação.")
    # Com lacuna de fonte na fala, o corte de 400 sacrifica o 2º evento (ver `_montar_fala`): o 1º é o reconvocado.
    assert f"Confirmado {modelo.formatar_intervalo(dia, dia, 'dia')}" in voz["fala"]
    assert "Lacuna do calendário" in voz["fala"]
    assert "legada" not in json.dumps(voz, ensure_ascii=False)
    assert [e["estado"] for e in ev_voz].count("Confirmado") == 1
    assert [e["estado"] for e in ev_voz].count("Inferido") == 1
    assert len(ev_voz) == len(prox["eventos"])  # paridade CLI/voz: nada a mais, nada a menos
    assert any("não escreve esse dia" in lac["mensagem"] for lac in voz["catalisadores"]["lacunas"])
    _sem_ordem_voz(voz)

    # --- MCP: mesmo payload da CLI/voz ---
    async def _mcp():
        r = await server.mcp.call_tool("resumo_para_voz", {"desde": "2000-01-01"})
        bruto = r[0][0].text if isinstance(r, tuple) else r[0].text
        return json.loads(bruto)

    via_mcp = asyncio.run(_mcp())
    assert via_mcp["catalisadores"]["eventos"] == ev_voz
    assert via_mcp["fala"] == voz["fala"]


def test_aceite_req3_cli_e_resumo_para_voz_herdam_calendario(base, capsys):
    """Aceite REQ-3: a CLI e a voz usam a mesma seleção do calendário, sem sugerir ordem.

    O reconvocado confirmado entra nos próximos; o inferido fica distinto; cancelado e confirmação
    sem prova do dia ficam de fora. A lacuna permanece e a fala encerra com «Não é recomendação.».
    """
    from datetime import timedelta

    from investir.gestoras import cli as gcli
    from investir.gestoras.catalisadores import banco as gcal
    from investir.gestoras.catalisadores import modelo
    from investir.terminal import investigacoes

    ct, cp = base
    hoje = date.today()
    dia = hoje + timedelta(days=30)
    dia_inf = hoje + timedelta(days=50)
    dia_venc = hoje - timedelta(days=40)
    br = f"{dia:%d/%m/%Y}"

    def prova(trecho, publicado):
        url = f"https://dados.cvm.gov.br/doc/aceite249-{abs(hash(trecho))}.txt"
        sha = artefatos.registrar(cp, url, "cvm", trecho.encode(), "text/plain")
        ev = evidencia.registrar(ct, EvidenciaEntrada(
            fonte="cvm", sha256=sha, localizador="p. 1", publicado_em=publicado, as_of=publicado, trecho=trecho,
        ), cp)
        assert ev.trecho_conferido and ev.conteudo_sha256 == sha and len(sha) == 64
        return ev.id, sha

    chave = "ev:empresa:cvm:5410:assembleia:age:aumento-capital-social"
    age = modelo.Catalisador(
        sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="assembleia",
        descricao="AGE Aumento de Capital Social", data_inicio=dia, data_fim=dia,
        precisao="dia", origem="ipe", ref="ipe-cal:AGE-249",
    )
    p0, p1, p2 = hoje - timedelta(days=30), hoje - timedelta(days=20), hoje - timedelta(days=10)
    ev_conv, _ = prova(f"AGE Aumento de Capital Social convocada para {br}", p0)
    ev_canc, _ = prova("Cancelamento da AGE Aumento de Capital Social", p1)
    ev_rec, sha_rec = prova(f"AGE Aumento de Capital Social reconvocada para {br}", p2)
    r0 = gcal.registrar_revisao(
        ct, age, estado="confirmado", evidencia=ev_conv, autor="teste",
        evento_chave=chave, publicado_em=p0, versao_fonte="1",
    )
    gcal.registrar_revisao(
        ct, None, estado="invalidado", evidencia=ev_canc, autor="teste",
        evento_chave=chave, publicado_em=p1, versao_fonte="2", sinal_revisao="cancelamento",
    )
    r2 = gcal.registrar_revisao(
        ct, age, estado="confirmado", evidencia=ev_rec, autor="teste",
        evento_chave=chave, publicado_em=p2, versao_fonte="3",
    )
    id_rec, id_orig = r2["id"], r0["id"]
    ev_ago, _ = prova(f"AGO 2026 marcada para {br}", p2)
    ct.execute(
        """INSERT INTO gc_catalisadores (id, sujeito, ticker, tipo, descricao, data_inicio, data_fim,
           precisao, origem, regra, evidencia, impacto, medida, substitui, autor, registrado_em)
           VALUES ('k249ace1e0abcdef','empresa:cvm:5410','WEGE3','resultado','Resultados 3T26 importado',
           ?,?,'dia','ipe','',?, '', NULL, NULL,'teste','2026-01-01T00:00:00+00:00')""",
        (dia.isoformat(), dia.isoformat(), ev_ago),
    )
    ct.execute(
        "INSERT INTO gc_estados (catalisador, ts, estado, evidencia, nota, autor) VALUES (?,?,?,?,?,?)",
        ("k249ace1e0abcdef", "2026-01-01T00:00:00+00:00", "confirmado", ev_ago, "", "teste"),
    )
    id_inf = gcal.registrar(ct, modelo.Catalisador(
        sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="checagem",
        descricao="Prazo do falsificador de margem",
        data_inicio=dia_inf, data_fim=dia_inf, precisao="dia", origem="falsificador",
        regra="checar_ate:oficina:1:revisao",
    ), "inferido", None, "teste")
    gcal.registrar(ct, modelo.Catalisador(
        sujeito="empresa:cvm:5410", ticker="WEGE3", tipo="resultado",
        descricao="ITR vencido sem prova",
        data_inicio=dia_venc, data_fim=dia_venc, precisao="dia", origem="ipe",
        regra="prazo_regulatorio:cvm_80",
    ), "inferido", None, "teste")
    ct.commit()

    assert gcli.main([
        "catalisadores", "proximos", "--hoje", hoje.isoformat(), "--horizonte", "365", "--limite", "5",
    ]) == 0
    prox = json.loads(capsys.readouterr().out)
    ids = [e["id"] for e in prox["eventos"]]
    assert ids[0] == id_rec and id_inf in ids
    assert id_orig not in ids and "k249ace1e0abcdef" not in ids
    assert all(e["descricao"] != "ITR vencido sem prova" for e in prox["eventos"])
    por_id = {e["id"]: e for e in prox["eventos"]}
    assert por_id[id_rec]["estado"] == "confirmado" and por_id[id_rec]["status_exibicao"] == "Confirmado"
    assert por_id[id_inf]["estado"] == "inferido" and por_id[id_inf]["status_exibicao"] == "Inferido"
    assert any(e["id"] != id_rec and e["status_exibicao"] == "Vencido, sem confirmação"
               for e in prox["vencidos_sem_confirmacao"])
    assert any("não escreve esse dia" in lac["mensagem"] for lac in prox["lacunas"])
    assert "Resultados 3T26 importado" not in json.dumps(prox["eventos"], ensure_ascii=False)

    assert gcli.main(["catalisadores", "ver", id_rec]) == 0
    det = json.loads(capsys.readouterr().out)
    assert det["estado"] == "confirmado"
    assert det["evidencia_resumo"]["conteudo_sha256"] == sha_rec
    assert any(r["tipo_transicao"] == "cancelamento" for r in det["historico_revisoes"])

    voz = investigacoes.resumo_para_voz(ct, None, "2000-01-01")
    ev_voz = voz["catalisadores"]["eventos"]
    assert [e["id"] for e in ev_voz] == ids
    assert ev_voz[0]["estado"] == "Confirmado" and ev_voz[0]["fonte"] == "CVM IPE"
    assert any(e["id"] == id_inf and e["estado"] == "Inferido" for e in ev_voz)
    assert all(e["estado"] not in ("Invalidado", "Sem prova da data") for e in ev_voz)
    assert any("não escreve esse dia" in lac["mensagem"] for lac in voz["catalisadores"]["lacunas"])
    assert any("sem confirmação" in lac["mensagem"] for lac in voz["catalisadores"]["lacunas"])
    assert len(voz["fala"]) <= 400 and voz["fala"].endswith("Não é recomendação.")
    assert f"Confirmado {modelo.formatar_intervalo(dia, dia, 'dia')}" in voz["fala"]
    assert "Lacuna do calendário" in voz["fala"] or "Lacuna:" in voz["fala"]
    assert "importado" not in voz["fala"]
    _sem_ordem_voz(voz)


def test_aceite_req3_resumo_para_voz_emissor_explicito_nao_mistura_ticker_duplicado(base, entrada):
    """Aceite REQ-3 (#260): identidade explícita prevalece sobre ticker compartilhado entre BR e EUA."""
    from datetime import timedelta

    from investir.gestoras.catalisadores import banco as gcal
    from investir.gestoras.catalisadores import modelo
    from investir.terminal import investigacoes

    ct, cp = base
    hoje = date.today()
    dia_br = hoje + timedelta(days=25)
    dia_us = hoje + timedelta(days=40)
    dia_uniq = hoje + timedelta(days=55)

    def prova(fonte, trecho, url):
        sha = artefatos.registrar(cp, url, fonte, trecho.encode(), "text/plain")
        ev = evidencia.registrar(ct, entrada.model_copy(update={
            "fonte": fonte, "sha256": sha, "trecho": trecho, "ancora": None,
            "publicado_em": hoje - timedelta(days=5), "as_of": hoje - timedelta(days=5),
        }), cp)
        assert ev.trecho_conferido
        return ev.id

    ev_br = prova("cvm", f"AGO da Soft Brasil em {dia_br:%d/%m/%Y}.",
                  "https://dados.cvm.gov.br/doc/req3-br-260.txt")
    ev_us = prova("sec", f"Form 10-K expected on {dia_us.isoformat()}.",
                  "https://www.sec.gov/Archives/edgar/data/789019/req3-us-260.txt")
    ev_uniq = prova("cvm", f"AGO da Unica em {dia_uniq:%d/%m/%Y}.",
                    "https://dados.cvm.gov.br/doc/req3-uniq-260.txt")

    cid_br = gcal.registrar(ct, modelo.Catalisador(
        sujeito="empresa:cvm:5410", ticker="SOFT", tipo="assembleia", descricao="AGO Soft Brasil",
        data_inicio=dia_br, data_fim=dia_br, precisao="dia", origem="ipe",
    ), "confirmado", ev_br, "teste")
    cid_us = gcal.registrar(ct, modelo.Catalisador(
        sujeito="empresa:sec:0000789019", ticker="SOFT", tipo="resultado", descricao="10-K Soft USA",
        data_inicio=dia_us, data_fim=dia_us, precisao="dia", origem="sec",
    ), "confirmado", ev_us, "teste")
    cid_uniq = gcal.registrar(ct, modelo.Catalisador(
        sujeito="empresa:cvm:88888", ticker="UNIQ", tipo="assembleia", descricao="AGO Unica",
        data_inicio=dia_uniq, data_fim=dia_uniq, precisao="dia", origem="ipe",
    ), "confirmado", ev_uniq, "teste")

    # Lacunas em rodadas distintas para cada emissor que compartilha o ticker SOFT
    gcal.registrar_rodada(
        ct, tipo="coleta", fonte="ipe", status="parcial",
        resumo={"lidos": 1},
        lacunas=[{"fonte": "ipe", "tipo": "sem_data_evento", "sujeito": "empresa:cvm:5410",
                  "mensagem": "Falta data da teleconferência BR (cvm:5410)."}],
        autor="teste",
    )
    gcal.registrar_rodada(
        ct, tipo="coleta", fonte="sec", status="parcial",
        resumo={"lidos": 1},
        lacunas=[{"fonte": "sec", "tipo": "sem_data_evento", "sujeito": "empresa:sec:0000789019",
                  "mensagem": "Falta data do 8-K EUA (sec:0000789019)."}],
        autor="teste",
    )
    ct.commit()

    # Identidade explícita não inclui ticker solto; forma com zeros à esquerda/curta é normalizada.
    assert investigacoes._sujeitos_investigacao(
        {"candidatos": [{"ticker": "SOFT", "id": "cvm:005410"}]}
    ) == ["empresa:cvm:5410"]
    assert investigacoes._sujeitos_investigacao(
        {"candidatos": [{"ticker": "SOFT", "emissor": "sec:789019"}]}
    ) == ["empresa:sec:0000789019"]
    assert investigacoes._sujeitos_investigacao(
        {"candidatos": [{"ticker": "UNIQ"}]}
    ) == ["UNIQ"]

    _gravar_investigacao(ct, 101, {
        "conclusao": "triagem_fechada",
        "candidatos": [{"ticker": "SOFT", "id": "cvm:5410", "motivos": [{"detalhe": "software BR"}]}],
        "lacunas": [{"pergunta": "Falta DFP anual BR?"}],
    })
    voz_br = investigacoes.resumo_para_voz(ct, 101)
    assert [ev["id"] for ev in voz_br["catalisadores"]["eventos"]] == [cid_br]
    assert all("Soft USA" not in ev["descricao"] for ev in voz_br["catalisadores"]["eventos"])
    assert any("cvm:5410" in lac["mensagem"] for lac in voz_br["catalisadores"]["lacunas"])
    assert all("sec:0000789019" not in lac["mensagem"] for lac in voz_br["catalisadores"]["lacunas"])
    assert "SEC EDGAR" not in voz_br["fala"] and "CVM IPE" in voz_br["fala"]
    assert len(voz_br["fala"]) <= 400 and voz_br["fala"].endswith("Não é recomendação.")
    _sem_ordem_voz(voz_br)

    _gravar_investigacao(ct, 102, {
        "conclusao": "triagem_fechada",
        "candidatos": [{"ticker": "SOFT", "emissor": "sec:789019", "motivos": [{"detalhe": "software EUA"}]}],
        "lacunas": [{"pergunta": "Falta 10-K anual EUA?"}],
    })
    voz_us = investigacoes.resumo_para_voz(ct, 102)
    assert [ev["id"] for ev in voz_us["catalisadores"]["eventos"]] == [cid_us]
    assert all("Soft Brasil" not in ev["descricao"] for ev in voz_us["catalisadores"]["eventos"])
    assert any("sec:0000789019" in lac["mensagem"] for lac in voz_us["catalisadores"]["lacunas"])
    assert all("cvm:5410" not in lac["mensagem"] for lac in voz_us["catalisadores"]["lacunas"])
    assert "CVM IPE" not in voz_us["fala"] and "SEC EDGAR" in voz_us["fala"]
    assert len(voz_us["fala"]) <= 400 and voz_us["fala"].endswith("Não é recomendação.")
    _sem_ordem_voz(voz_us)

    # Sem identidade explícita: fallback por ticker continua operando.
    _gravar_investigacao(ct, 103, {
        "conclusao": "triagem_fechada",
        "candidatos": [{"ticker": "UNIQ", "motivos": [{"detalhe": "ticker único sem emissor"}]}],
        "lacunas": [],
    })
    voz_uniq = investigacoes.resumo_para_voz(ct, 103)
    assert [ev["id"] for ev in voz_uniq["catalisadores"]["eventos"]] == [cid_uniq]
    assert len(voz_uniq["fala"]) <= 400 and voz_uniq["fala"].endswith("Não é recomendação.")
    _sem_ordem_voz(voz_uniq)


def test_aceite_req4_8k_negando_data_nunca_vira_confirmado_no_briefing(base, entrada):
    """Aceite REQ-4 (#260): 8-K negando data (coleta e registro forçado) nunca vira 'Confirmado' na voz."""
    from datetime import timedelta

    from investir.gestoras.catalisadores import banco as gcal
    from investir.gestoras.catalisadores import fontes
    from investir.terminal import investigacoes

    ct, cp = base
    hoje = date.today()
    dia_neg = hoje + timedelta(days=35)
    pub = hoje - timedelta(days=2)
    texto_8k = (
        f"Form 8-K Item 7.01: The Company will not report Q4 earnings on {dia_neg:%B %d, %Y} "
        "and has not scheduled a release date."
    )

    cp.execute("INSERT INTO emissores VALUES (?,?,?,?,?,?,?,?)",
               ("sec:0000789019", "MICROSOFT CORP", "US", "USD", None, "0000789019", '["MSFT"]', "Software"))
    sha_8k = artefatos.registrar(
        cp, "https://www.sec.gov/Archives/edgar/data/789019/8k-neg-260.txt", "sec",
        texto_8k.encode(), "text/plain",
    )
    cp.execute(
        """INSERT INTO documento_versoes
           (id, emissor, provedor, documento, documento_tipo, versao, versao_fonte,
            artefato_sha256, url, formato, titulo, publicado_em, periodo_inicio, periodo_fim,
            periodo_tipo, secoes_sha256, secoes_count, registrado_em)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            "dv-8k-neg-260", "sec:0000789019", "sec", "0000789019-26-000260", "8-K", 1, "1",
            sha_8k, "https://www.sec.gov/Archives/edgar/data/789019/8k-neg-260.txt", "txt",
            "Form 8-K negando data", pub.isoformat(), None, pub.isoformat(), "eventual",
            "0" * 64, 0, f"{pub.isoformat()}T12:00:00+00:00",
        ),
    )
    cp.commit()

    # 1) Via coleta de documentos M7 (8-K negando a data)
    gcal.preparar(ct)
    r_m7 = fontes.coletar_documentos_m7(ct, cp, sujeitos={"empresa:sec:0000789019"}, hoje=hoje)
    if r_m7.get("lacunas"):
        gcal.registrar_rodada(
            ct, tipo="coleta", fonte="sec", status="parcial",
            resumo={"documentos_lidos": r_m7["documentos_lidos"]},
            lacunas=r_m7["lacunas"], autor="teste",
        )
    ct.commit()

    _gravar_investigacao(ct, 104, {
        "conclusao": "triagem_fechada",
        "candidatos": [{"ticker": "MSFT", "id": "sec:0000789019", "motivos": [{"detalhe": "piloto EUA"}]}],
        "lacunas": [{"pergunta": "Falta data oficial de resultados."}],
    })
    voz_coleta = investigacoes.resumo_para_voz(ct, 104)
    assert voz_coleta["catalisadores"]["eventos"] == []
    assert "Confirmado" not in voz_coleta["fala"]
    assert "Confirmado" not in json.dumps(voz_coleta["catalisadores"]["eventos"], ensure_ascii=False)
    assert voz_coleta["catalisadores"]["lacunas"], voz_coleta["catalisadores"]
    assert "Lacuna do calendário" in voz_coleta["fala"]
    assert len(voz_coleta["fala"]) <= 400 and voz_coleta["fala"].endswith("Não é recomendação.")
    _sem_ordem_voz(voz_coleta)

    # 2) Registro forçado no banco com estado='confirmado' e evidência 8-K que nega a data
    ev_neg = evidencia.registrar(ct, entrada.model_copy(update={
        "fonte": "sec", "sha256": sha_8k, "trecho": texto_8k, "ancora": None,
        "publicado_em": pub, "as_of": pub,
    }), cp)
    ct.execute(
        """INSERT INTO gc_catalisadores (id, sujeito, ticker, tipo, descricao, data_inicio, data_fim,
           precisao, origem, regra, evidencia, impacto, medida, substitui, autor, registrado_em)
           VALUES ('k2608a0000000001','empresa:sec:0000789019','MSFT','resultado','Q4 earnings 8-K negado',
           ?,?,'dia','sec','',?, '', NULL, NULL,'teste','2026-01-01T00:00:00+00:00')""",
        (dia_neg.isoformat(), dia_neg.isoformat(), ev_neg.id),
    )
    ct.execute(
        "INSERT INTO gc_estados (catalisador, ts, estado, evidencia, nota, autor) VALUES (?,?,?,?,?,?)",
        ("k2608a0000000001", "2026-01-01T00:00:00+00:00", "confirmado", ev_neg.id, "forçado", "teste"),
    )
    ct.commit()

    # Defesa em profundidade em `_linha_evento_voz`
    assert investigacoes._linha_evento_voz({
        "id": "k2608a0000000001", "estado": "confirmado", "confirmacao_sem_prova": True,
        "status_exibicao": "Confirmado", "data_inicio": dia_neg.isoformat(), "origem": "sec", "ticker": "MSFT",
    })["estado"] == "Sem prova da data"
    assert investigacoes._linha_evento_voz({
        "id": "k2608a0000000001", "estado": "confirmado", "comprovado": False,
        "data_inicio": dia_neg.isoformat(), "origem": "sec", "ticker": "MSFT",
    })["estado"] == "Sem prova da data"

    voz_forc = investigacoes.resumo_para_voz(ct, 104)
    assert voz_forc["catalisadores"]["eventos"] == []
    assert "Confirmado" not in voz_forc["fala"]
    assert "Confirmado" not in json.dumps(voz_forc["catalisadores"]["eventos"], ensure_ascii=False)
    assert voz_forc["catalisadores"]["lacunas"], voz_forc["catalisadores"]
    assert "Lacuna do calendário" in voz_forc["fala"]
    assert len(voz_forc["fala"]) <= 400 and voz_forc["fala"].endswith("Não é recomendação.")
    _sem_ordem_voz(voz_forc)
