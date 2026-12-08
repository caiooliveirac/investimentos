"""Testes determinísticos de versionamento, normalização e diff de documentos CVM/SEC.

Todos os documentos são sintéticos, offline e executados com modelo completamente desligado.
"""

from __future__ import annotations

import io
import json
import os
import sqlite3
from datetime import UTC, date, datetime

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from investir.pesquisa import artefatos, banco, documentos as doc
from investir.teses import evidencia as oficina


@pytest.fixture
def c(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    monkeypatch.delenv("INVESTIR_LLM", raising=False)
    conn = banco.conectar()
    yield conn
    conn.close()


def _escape_pdf_texto(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _pdf_multipagina(paginas: list[list[str]]) -> bytes:
    """Gera PDF sintético multipágina com linhas de texto legíveis via pypdf."""
    pdf = PdfWriter()
    for linhas in paginas:
        page = pdf.add_blank_page(width=612, height=792)
        font = pdf._add_object(DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }))
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        comandos = ["BT", "/F1 11 Tf", "50 740 Td", "16 TL"]
        for i, linha in enumerate(linhas):
            esc = _escape_pdf_texto(linha)
            if i == 0:
                comandos.append(f"({esc}) Tj")
            else:
                comandos.append(f"T* ({esc}) Tj")
        comandos.append("ET")
        stream = DecodedStreamObject()
        stream.set_data("\n".join(comandos).encode("latin-1"))
        page[NameObject("/Contents")] = pdf._add_object(stream)
    buf = io.BytesIO()
    pdf.write(buf)
    return buf.getvalue()


# ------------------------------------------------------------------ registro, imutabilidade e SQLite
def test_registrar_versoes_cvm_e_sec_pdf_html_txt_preserva_publicado_em(c):
    pdf_v1 = _pdf_multipagina([
        ["4. Fatores de Risco", "A companhia esta exposta a variacao cambial."],
        ["Nota Explicativa 14 - Arrendamentos", "Passivo de arrendamento IFRS 16 de R$ 100 milhoes."],
    ])
    pdf_v2 = _pdf_multipagina([
        ["4. Fatores de Risco", "A companhia esta exposta a variacao cambial e risco de cadeia de suprimentos."],
        ["Nota Explicativa 14 - Arrendamentos", "Passivo de arrendamento IFRS 16 de R$ 120 milhoes."],
    ])

    v1 = doc.registrar_versao(
        c,
        emissor="cvm:005410",
        documento="DFP-2024",
        documento_tipo="DFP",
        conteudo=pdf_v1,
        url="https://dados.cvm.gov.br/exemplo/dfp_2024_v1.pdf",
        publicado_em="2025-02-20",
        periodo_inicio="2024-01-01",
        periodo_fim="2024-12-31",
        periodo_tipo="anual",
        versao_fonte="v1",
        titulo="DFP 2024 Original",
        coletado_em=datetime(2025, 2, 21, 10, 0, tzinfo=UTC),
    )
    v2 = doc.registrar_versao(
        c,
        emissor="cvm:5410",
        documento="DFP-2024",
        documento_tipo="DFP",
        conteudo=pdf_v2,
        url="https://dados.cvm.gov.br/exemplo/dfp_2024_v2.pdf",
        publicado_em="2025-06-01",
        periodo_inicio="2024-01-01",
        periodo_fim="2024-12-31",
        periodo_tipo="anual",
        versao_fonte="v2",
        titulo="DFP 2024 Reapresentada",
        coletado_em=datetime(2025, 6, 2, 10, 0, tzinfo=UTC),
    )

    assert v1.emissor == "cvm:5410" and v1.provedor == "cvm" and v1.formato == "pdf"
    assert v1.versao == 1 and v2.versao == 2
    assert v1.id != v2.id and v1.artefato_sha256 != v2.artefato_sha256

    # Versão 1 preservada intacta no banco e no disco
    v1_lida = doc.obter_versao(c, v1.id)
    assert v1_lida is not None
    assert v1_lida.publicado_em == "2025-02-20"
    assert v1_lida.versao == 1
    assert artefatos.ler(c, v1.artefato_sha256) == pdf_v1
    assert artefatos.ler(c, v2.artefato_sha256) == pdf_v2

    # SEC em HTML e TXT
    html_10k = (
        b"<html><body>"
        b"<h1>Item 1A. Risk Factors</h1><p>Supply chain disruptions could affect operations.</p>"
        b"<h1>Item 7. Management's Discussion and Analysis</h1><p>Revenue grew 10% in 2024.</p>"
        b"</body></html>"
    )
    v_sec_html = doc.registrar_versao(
        c,
        emissor="sec:789019",
        documento="10-K-2024",
        documento_tipo="10-K",
        conteudo=html_10k,
        url="https://www.sec.gov/Archives/edgar/data/789019/000078901925000010/form10k.htm",
        publicado_em="2025-02-15",
        periodo_inicio="2024-01-01",
        periodo_fim="2024-12-31",
        periodo_tipo="anual",
        versao_fonte="0000789019-25-000010",
    )
    assert v_sec_html.emissor == "sec:0000789019" and v_sec_html.provedor == "sec"
    assert v_sec_html.formato == "html" and v_sec_html.secoes_count == 2

    txt_8k = (
        b"[p\xc3\xa1gina 1]\n"
        b"Item 2.02. Results of Operations\n"
        b"Full-year guidance for revenue is $10.5 billion.\n"
    )
    v_sec_txt = doc.registrar_versao(
        c,
        emissor="sec:0000789019",
        documento="8-K:resultados",
        documento_tipo="8-K",
        conteudo=txt_8k,
        url="https://www.sec.gov/Archives/edgar/data/789019/000078901925000020/release.txt",
        publicado_em="2025-04-25",
        periodo_fim="2025-03-31",
        periodo_tipo="eventual",
        versao_fonte="0000789019-25-000020",
    )
    assert v_sec_txt.formato == "txt" and v_sec_txt.secoes[0].secao_id == "sec:item-2-02"
    assert v_sec_txt.secoes[0].categoria == "guidance"


def test_idempotencia_conflito_metadados_e_triggers_so_acrescimo(c):
    conteudo = b"## Fatores de Risco\nRisco de credito controlado.\n"
    kw = dict(
        emissor="cvm:5410",
        documento="DFP-2024",
        documento_tipo="DFP",
        conteudo=conteudo,
        url="https://dados.cvm.gov.br/exemplo/dfp_2024.txt",
        publicado_em="2025-02-20",
        periodo_inicio="2024-01-01",
        periodo_fim="2024-12-31",
        periodo_tipo="anual",
        versao_fonte="v1",
    )
    v1 = doc.registrar_versao(c, **kw)
    v1_rep = doc.registrar_versao(c, **kw)
    assert v1_rep.id == v1.id and v1_rep.versao == 1
    assert c.execute("SELECT COUNT(*) FROM documento_versoes").fetchone()[0] == 1

    # Metadados críticos conflitantes -> ValueError sem sobrescrever
    for campo, valor_novo in (
        ("publicado_em", "2025-03-01"),
        ("periodo_fim", "2024-09-30"),
        ("periodo_inicio", "2024-02-01"),
        ("periodo_tipo", "semestral"),
        ("documento_tipo", "ITR"),
    ):
        with pytest.raises(ValueError, match="metadados conflitantes"):
            doc.registrar_versao(c, **(kw | {campo: valor_novo}))
    assert doc.obter_versao(c, v1.id).publicado_em == "2025-02-20"
    assert c.execute("SELECT COUNT(*) FROM documento_versoes").fetchone()[0] == 1

    # Triggers de só acréscimo bloqueiam UPDATE e DELETE diretos em ambas as novas tabelas
    with pytest.raises(sqlite3.IntegrityError, match="só acréscimo"):
        c.execute("UPDATE documento_versoes SET publicado_em='2025-09-09' WHERE id=?", (v1.id,))
    with pytest.raises(sqlite3.IntegrityError, match="só acréscimo"):
        c.execute("DELETE FROM documento_versoes WHERE id=?", (v1.id,))
    with pytest.raises(sqlite3.IntegrityError, match="só acréscimo"):
        c.execute("UPDATE documento_secoes SET titulo='Alterado' WHERE versao_id=?", (v1.id,))
    with pytest.raises(sqlite3.IntegrityError, match="só acréscimo"):
        c.execute("DELETE FROM documento_secoes WHERE versao_id=?", (v1.id,))

    # Trigger BEFORE INSERT exige artefato existente com o mesmo provedor
    sha_inexistente = "f" * 64
    with pytest.raises(sqlite3.IntegrityError, match="artefato inexistente ou provedor divergente"):
        c.execute(
            """INSERT INTO documento_versoes VALUES (
                'dv0000000000000001', 'cvm:5410', 'cvm', 'DFP-X', 'DFP', 1, '', ?, 'https://x.invalid',
                'txt', '', '2025-02-20', '2024-01-01', '2024-12-31', 'anual', ?, 0, '2025-02-20T00:00:00+00:00'
            )""",
            (sha_inexistente, "a" * 64),
        )

    # Artefato existente mas de provedor diferente ('sec') -> bloqueado no trigger
    sha_sec = artefatos.registrar(c, "https://www.sec.gov/x.txt", "sec", b"conteudo sec distinto")
    with pytest.raises(sqlite3.IntegrityError, match="artefato inexistente ou provedor divergente"):
        c.execute(
            """INSERT INTO documento_versoes VALUES (
                'dv0000000000000002', 'cvm:5410', 'cvm', 'DFP-Y', 'DFP', 1, '', ?, 'https://x.invalid',
                'txt', '', '2025-02-20', '2024-01-01', '2024-12-31', 'anual', ?, 0, '2025-02-20T00:00:00+00:00'
            )""",
            (sha_sec, "a" * 64),
        )

    # Trigger BEFORE INSERT em documento_secoes exige versao_id existente
    with pytest.raises(sqlite3.IntegrityError, match="versão de documento inexistente"):
        c.execute(
            """INSERT INTO documento_secoes VALUES (
                'dv9999999999999999', 1, 'secao:teste', 'Teste', 'geral', NULL, NULL, 'loc', ?, 10
            )""",
            ("b" * 64,),
        )

    # Tabelas legadas continuam permitindo manutenção habitual (sem triggers nas antigas)
    c.execute("UPDATE artefatos SET termos='ok' WHERE sha256=?", (sha_sec,))
    c.execute("DELETE FROM artefatos WHERE sha256=?", (sha_sec,))


def test_validacoes_emissor_datas_e_excecao_fre(c):
    base = dict(
        emissor="cvm:5410",
        documento="DFP-2024",
        documento_tipo="DFP",
        conteudo=b"Texto simples.",
        url="https://dados.cvm.gov.br/exemplo/doc.txt",
        publicado_em="2025-02-20",
        periodo_inicio="2024-01-01",
        periodo_fim="2024-12-31",
        periodo_tipo="anual",
    )

    for emissor_ruim in ("", "cvm:0", "cvm:abc", "sec:0", "sec:12345678901", "b3:WEGE3", " cvm:5410"):
        with pytest.raises(ValueError):
            doc.registrar_versao(c, **(base | {"emissor": emissor_ruim}))

    # Provedor incoerente com tipo de documento ou com prefixo do emissor
    with pytest.raises(ValueError, match="incompatível"):
        doc.registrar_versao(c, **(base | {"documento_tipo": "10-K"}))
    with pytest.raises(ValueError, match="diverge"):
        doc.registrar_versao(c, **(base | {"provedor": "sec"}))
    with pytest.raises(ValueError, match="incompatível"):
        doc.registrar_versao(c, **(base | {"emissor": "sec:789019", "documento_tipo": "DFP"}))

    # Datas inválidas ou fora de ordem
    with pytest.raises(ValueError, match="periodo_inicio"):
        doc.registrar_versao(c, **(base | {"periodo_inicio": "2025-01-02", "periodo_fim": "2024-12-31"}))
    with pytest.raises(ValueError, match="periodo_fim não pode ser posterior"):
        doc.registrar_versao(c, **(base | {"publicado_em": "2024-10-01", "periodo_fim": "2024-12-31"}))
    with pytest.raises(ValueError, match="ISO"):
        doc.registrar_versao(c, **(base | {"publicado_em": "2025-2-20"}))
    with pytest.raises(ValueError, match="vazio"):
        doc.registrar_versao(c, **(base | {"conteudo": b""}))

    # Exceção explícita: FRE anual de referência permite periodo_fim no fim do mesmo ano de publicação
    v_fre = doc.registrar_versao(
        c,
        emissor="cvm:5410",
        documento="FRE-2025",
        documento_tipo="FRE",
        conteudo=b"4. Fatores de Risco\nRisco de mercado.\n",
        url="https://dados.cvm.gov.br/exemplo/fre_2025.txt",
        publicado_em="2025-05-30",
        periodo_inicio="2025-01-01",
        periodo_fim="2025-12-31",
        periodo_tipo="anual",
        versao_fonte="v1",
    )
    assert v_fre.documento_tipo == "FRE" and v_fre.periodo_fim == "2025-12-31"

    # FRE com ano futuro além do ano de publicação continua bloqueado
    with pytest.raises(ValueError, match="periodo_fim não pode ser posterior"):
        doc.registrar_versao(
            c,
            emissor="cvm:5410",
            documento="FRE-2026",
            documento_tipo="FRE",
            conteudo=b"Texto.",
            url="https://dados.cvm.gov.br/exemplo/fre_2026.txt",
            publicado_em="2025-05-30",
            periodo_fim="2026-12-31",
            periodo_tipo="anual",
        )


def test_listar_versoes_corte_point_in_time(c):
    for pub, versao_src, corpo in (
        ("2025-02-20", "v1", b"## Riscos\nVersao 1."),
        ("2025-05-10", "v2", b"## Riscos\nVersao 2."),
        ("2025-08-15", "v3", b"## Riscos\nVersao 3."),
    ):
        doc.registrar_versao(
            c,
            emissor="cvm:5410",
            documento="DFP-2024",
            documento_tipo="DFP",
            conteudo=corpo,
            url=f"https://dados.cvm.gov.br/exemplo/dfp_{versao_src}.txt",
            publicado_em=pub,
            periodo_inicio="2024-01-01",
            periodo_fim="2024-12-31",
            periodo_tipo="anual",
            versao_fonte=versao_src,
        )

    assert [v.versao for v in doc.listar_versoes(c, "cvm:5410", "DFP-2024")] == [1, 2, 3]
    assert [v.versao for v in doc.listar_versoes(c, "cvm:005410", "DFP-2024", ate="2025-02-19")] == []
    assert [v.versao for v in doc.listar_versoes(c, "cvm:5410", "DFP-2024", ate="2025-02-20")] == [1]
    assert [v.versao for v in doc.listar_versoes(c, "cvm:5410", "DFP-2024", ate=date(2025, 6, 1))] == [1, 2]
    assert [v.versao for v in doc.listar_versoes(c, "cvm:5410", ate="2025-12-31")] == [1, 2, 3]


# ------------------------------------------------------------------ normalização por seções
def test_normalizar_pdf_multipagina_e_compatibilidade_texto_pdf():
    pdf = _pdf_multipagina([
        ["Item 1A. Risk Factors", "Supply chain disruptions could reduce gross margins."],
        ["Customer concentration increased in the industrial segment."],
        ["Item 7. Management's Discussion and Analysis", "Total revenue grew 12 percent in 2025."],
        ["Note 14 - Leases", "Operating lease liabilities totaled $250 million under ASC 842."],
    ])
    secoes_pdf = doc.normalizar_secoes(pdf, documento_rotulo="10-K")
    assert [s.secao_id for s in secoes_pdf] == ["sec:item-1a", "sec:item-7", "nota:leases"]
    assert (secoes_pdf[0].pagina_inicio, secoes_pdf[0].pagina_fim) == (1, 2)
    assert "p. 1-2" in secoes_pdf[0].localizador
    assert secoes_pdf[0].categoria == "riscos"
    assert (secoes_pdf[1].pagina_inicio, secoes_pdf[1].pagina_fim) == (3, 3)
    assert "p. 3" in secoes_pdf[1].localizador
    assert (secoes_pdf[2].pagina_inicio, secoes_pdf[2].pagina_fim) == (4, 4)
    assert secoes_pdf[2].categoria == "arrendamentos"

    # Compatível com marcadores [página N] de teses.evidencia.texto_pdf
    extraido = oficina.texto_pdf(pdf)
    secoes_txt = doc.normalizar_secoes(extraido.encode("utf-8"), formato="txt", documento_rotulo="10-K")
    assert [(s.secao_id, s.pagina_inicio, s.pagina_fim, s.hash_secao) for s in secoes_txt] == [
        (s.secao_id, s.pagina_inicio, s.pagina_fim, s.hash_secao) for s in secoes_pdf
    ]
    for s in secoes_pdf:
        assert oficina.localizar(s.texto_bruto, extraido)


def test_normalizar_notas_renumeradas_repetidas_fallback_e_html_ignora_script():
    # Notas renumeradas produzem mesmo secao_id canônico preservando título e número originais
    txt_2024 = (
        b"[p\xc3\xa1gina 5]\n"
        b"Nota Explicativa 14 - Arrendamentos\n"
        b"Os contratos de arrendamento totalizam R$ 100 milhoes.\n\n"
        b"[p\xc3\xa1gina 8]\n"
        b"Nota Explicativa 21 - Receita por Geografia\n"
        b"Brasil representou 60% e Exterior 40%.\n"
    )
    txt_2025 = (
        b"[p\xc3\xa1gina 6]\n"
        b"Nota Explicativa 15 - Arrendamentos\n"
        b"Os contratos de arrendamento totalizam R$ 145 milhoes.\n\n"
        b"[p\xc3\xa1gina 9]\n"
        b"Nota Explicativa 22 - Receita por Geografia\n"
        b"Brasil representou 55% e Exterior 45%.\n"
    )
    s24 = doc.normalizar_secoes(txt_2024, documento_rotulo="DFP")
    s25 = doc.normalizar_secoes(txt_2025, documento_rotulo="DFP")
    assert [s.secao_id for s in s24] == ["nota:arrendamentos", "nota:receita-por-geografia"]
    assert [s.secao_id for s in s25] == ["nota:arrendamentos", "nota:receita-por-geografia"]
    assert s24[0].titulo == "Nota Explicativa 14 - Arrendamentos"
    assert s25[0].titulo == "Nota Explicativa 15 - Arrendamentos"
    assert "Nota Explicativa 14" in s24[0].localizador and "p. 5" in s24[0].localizador
    assert "Nota Explicativa 15" in s25[0].localizador and "p. 6" in s25[0].localizador
    assert [s.categoria for s in s24] == ["arrendamentos", "receita_geografia"]

    # Desambiguação determinística (#2, #3) para cabeçalhos repetidos
    repetido = b"# Resumo\nBloco A.\n# Resumo\nBloco B.\n# Resumo\nBloco C.\n"
    s_rep = doc.normalizar_secoes(repetido)
    assert [s.secao_id for s in s_rep] == ["secao:resumo", "secao:resumo#2", "secao:resumo#3"]

    # Fallback documento-completo para documento curto sem cabeçalhos
    curto = b"Comunicado breve sem titulo estrutural informando encerramento do programa."
    s_curto = doc.normalizar_secoes(curto, documento_rotulo="IPE")
    assert len(s_curto) == 1
    assert s_curto[0].secao_id == "documento-completo"
    assert s_curto[0].categoria == "geral"

    # HTML ignora script, style, noscript, svg, nav, footer, header, form
    html = (
        b"<html><head><title>Filing 10-K</title>"
        b"<style>body { color: red; } h1 { display: block; }</style>"
        b"<script>const fake = '<h1>Item 1A. Fake Risk</h1>'; alert('xss');</script>"
        b"</head><body>"
        b"<header><h1>Cabecalho Site</h1></header>"
        b"<nav><h2>Menu Navegacao</h2></nav>"
        b"<noscript><p>Ative JavaScript</p></noscript>"
        b"<svg><text>Grafico SVG</text></svg>"
        b"<form><input value='ignorar'/><p>Formulario</p></form>"
        b"<h2>Item 1A. Risk Factors</h2>"
        b"<p>Tariff volatility may increase input costs.</p>"
        b"<h3>Guidance 2026</h3>"
        b"<p>Management expects revenue between $1.2B and $1.3B.</p>"
        b"<footer><p>Rodape institucional</p></footer>"
        b"</body></html>"
    )
    s_html = doc.normalizar_secoes(html, documento_rotulo="10-K")
    assert [s.secao_id for s in s_html] == ["sec:item-1a", "secao:guidance-2026"]
    assert [s.categoria for s in s_html] == ["riscos", "guidance"]
    texto_total = " ".join(s.texto_bruto for s in s_html)
    for proibido in ("alert", "Fake Risk", "Menu Navegacao", "Rodape", "Ative JavaScript", "Grafico SVG", "Formulario", "Cabecalho Site"):
        assert proibido not in texto_total


# ------------------------------------------------------------------ diff determinístico e reprodutibilidade
def test_diff_reapresentacao_e_evolucao_anual_com_provas_e_reprodutibilidade(c, tmp_path, monkeypatch):
    # Reapresentação CVM: DFP 2024 v1 -> DFP 2024 v2 (mesmo período)
    dfp_v1 = (
        b"[p\xc3\xa1gina 1]\n"
        b"4. Fatores de Risco\n"
        b"A companhia monitora o risco cambial no Brasil. O risco de liquidez permanece baixo.\n\n"
        b"[p\xc3\xa1gina 2]\n"
        b"Nota Explicativa 14 - Arrendamentos\n"
        b"O passivo de arrendamento em 31/12/2024 era de R$ 100 milhoes.\n\n"
        b"[p\xc3\xa1gina 3]\n"
        b"Nota Explicativa 19 - Seguros\n"
        b"Cobertura integral dos ativos industriais.\n"
    )
    dfp_v2 = (
        b"[p\xc3\xa1gina 1]\n"
        b"4. Fatores de Risco\n"
        b"A companhia monitora o risco cambial no Brasil. O risco de liquidez permanece baixo.\n\n"
        b"[p\xc3\xa1gina 2]\n"
        b"Nota Explicativa 14 - Arrendamentos\n"
        b"O passivo de arrendamento em 31/12/2024 foi reapresentado para R$ 135 milhoes.\n\n"
        b"[p\xc3\xa1gina 4]\n"
        b"Nota Explicativa 22 - Receita por Geografia\n"
        b"Receita no Brasil foi de R$ 800 milhoes e no exterior de R$ 400 milhoes.\n"
    )
    v1 = doc.registrar_versao(
        c, emissor="cvm:5410", documento="DFP-2024", documento_tipo="DFP", conteudo=dfp_v1,
        url="https://dados.cvm.gov.br/exemplo/dfp_2024_v1.txt",
        publicado_em="2025-02-20", periodo_inicio="2024-01-01", periodo_fim="2024-12-31",
        periodo_tipo="anual", versao_fonte="v1",
    )
    v2 = doc.registrar_versao(
        c, emissor="cvm:5410", documento="DFP-2024", documento_tipo="DFP", conteudo=dfp_v2,
        url="https://dados.cvm.gov.br/exemplo/dfp_2024_v2.txt",
        publicado_em="2025-06-01", periodo_inicio="2024-01-01", periodo_fim="2024-12-31",
        periodo_tipo="anual", versao_fonte="v2",
    )

    # Execução 1 (INVESTIR_LLM ausente) e Execução 2 (INVESTIR_LLM='nenhum')
    monkeypatch.delenv("INVESTIR_LLM", raising=False)
    d1 = doc.diff_versoes(c, v1.id, v2.id)
    monkeypatch.setenv("INVESTIR_LLM", "nenhum")
    d2 = doc.diff_versoes(c, v1.id, v2.id)

    assert d1 == d2
    assert d1["diff_hash"] == d2["diff_hash"]
    assert json.dumps(d1, sort_keys=True) == json.dumps(d2, sort_keys=True)
    assert d1["modo"] == "deterministico" and d1["chamadas_modelo"] == 0
    assert d1["compativel"] is True and d1["status"] == "ok"
    assert d1["tipo_comparacao"] == "reapresentacao"
    assert d1["lacunas"] == []

    por_sec = {s["secao_id"]: s for s in d1["secoes"]}
    assert por_sec["secao:fatores-de-risco"]["status"] == "inalterada"
    assert por_sec["secao:fatores-de-risco"]["hunks"] == []
    assert por_sec["nota:arrendamentos"]["status"] == "alterada"
    assert por_sec["nota:receita-por-geografia"]["status"] == "adicionada"
    assert por_sec["nota:seguros"]["status"] == "removida"

    hunk_arr = por_sec["nota:arrendamentos"]["hunks"][0]
    assert hunk_arr["operacao"] == "alterada"
    assert "R$ 100 milhoes" in hunk_arr["trecho_anterior"]
    assert "R$ 135 milhoes" in hunk_arr["trecho_atual"]
    assert hunk_arr["contexto_anterior"] and hunk_arr["contexto_atual"]
    for lado, ver, pg in (("prova_anterior", v1, 2), ("prova_atual", v2, 2)):
        p = hunk_arr[lado]
        assert p["artefato_sha256"] == ver.artefato_sha256
        assert p["secao_id"] == "nota:arrendamentos"
        assert p["pagina"] == pg
        assert "p. 2" in p["localizador"]
        assert p["periodo"] == {"inicio": "2024-01-01", "fim": "2024-12-31", "tipo": "anual"}
        assert p["publicado_em"] == ver.publicado_em

    # Evolução anual (2024 -> 2025) com nota renumerada (14 -> 15)
    dfp_2025 = (
        b"[p\xc3\xa1gina 1]\n"
        b"4. Fatores de Risco\n"
        b"A companhia monitora o risco cambial no Brasil. Novo risco regulatorio ambiental em 2025.\n\n"
        b"[p\xc3\xa1gina 3]\n"
        b"Nota Explicativa 15 - Arrendamentos\n"
        b"O passivo de arrendamento em 31/12/2025 avancou para R$ 180 milhoes.\n"
    )
    v2025 = doc.registrar_versao(
        c, emissor="cvm:5410", documento="DFP-2025", documento_tipo="DFP", conteudo=dfp_2025,
        url="https://dados.cvm.gov.br/exemplo/dfp_2025_v1.txt",
        publicado_em="2026-02-20", periodo_inicio="2025-01-01", periodo_fim="2025-12-31",
        periodo_tipo="anual", versao_fonte="v1",
    )
    d_evol = doc.diff_versoes(c, v2.id, v2025.id)
    assert d_evol["compativel"] is True and d_evol["tipo_comparacao"] == "evolucao_periodo"
    sec_arr = {s["secao_id"]: s for s in d_evol["secoes"]}["nota:arrendamentos"]
    assert sec_arr["status"] == "alterada"
    assert sec_arr["titulo_anterior"] == "Nota Explicativa 14 - Arrendamentos"
    assert sec_arr["titulo_atual"] == "Nota Explicativa 15 - Arrendamentos"
    assert sec_arr["hunks"][0]["prova_anterior"]["pagina"] == 2
    assert sec_arr["hunks"][0]["prova_atual"]["pagina"] == 3

    # Reapresentação SEC: 10-K -> 10-K/A
    k_orig = b"<html><body><h1>Item 1A. Risk Factors</h1><p>Raw material costs rose 5%.</p></body></html>"
    k_emenda = b"<html><body><h1>Item 1A. Risk Factors</h1><p>Raw material costs rose 8% due to tariffs.</p></body></html>"
    v_10k = doc.registrar_versao(
        c, emissor="sec:0000789019", documento="10-K-2024", documento_tipo="10-K", conteudo=k_orig,
        url="https://www.sec.gov/Archives/edgar/data/789019/000078901925000001/k.htm",
        publicado_em="2025-02-10", periodo_inicio="2024-01-01", periodo_fim="2024-12-31",
        periodo_tipo="anual", versao_fonte="0000789019-25-000001",
    )
    v_10ka = doc.registrar_versao(
        c, emissor="sec:0000789019", documento="10-K-2024", documento_tipo="10-K/A", conteudo=k_emenda,
        url="https://www.sec.gov/Archives/edgar/data/789019/000078901925000002/ka.htm",
        publicado_em="2025-04-01", periodo_inicio="2024-01-01", periodo_fim="2024-12-31",
        periodo_tipo="anual", versao_fonte="0000789019-25-000002",
    )
    d_sec = doc.diff_versoes(c, v_10k.id, v_10ka.id)
    assert d_sec["compativel"] is True and d_sec["tipo_comparacao"] == "reapresentacao"
    assert d_sec["secoes"][0]["secao_id"] == "sec:item-1a"
    assert d_sec["secoes"][0]["status"] == "alterada"
    assert "rose 5%" in d_sec["secoes"][0]["hunks"][0]["trecho_anterior"]
    assert "rose 8% due to tariffs" in d_sec["secoes"][0]["hunks"][0]["trecho_atual"]

    # Reprodutibilidade entre dois bancos distintos (timestamps de registro diferentes)
    outro_home = tmp_path / "segundo_home"
    monkeypatch.setenv("INVESTIR_HOME", str(outro_home))
    c2 = banco.conectar()
    try:
        v1_b = doc.registrar_versao(
            c2, emissor="cvm:5410", documento="DFP-2024", documento_tipo="DFP", conteudo=dfp_v1,
            url="https://dados.cvm.gov.br/exemplo/dfp_2024_v1.txt",
            publicado_em="2025-02-20", periodo_inicio="2024-01-01", periodo_fim="2024-12-31",
            periodo_tipo="anual", versao_fonte="v1",
        )
        v2_b = doc.registrar_versao(
            c2, emissor="cvm:5410", documento="DFP-2024", documento_tipo="DFP", conteudo=dfp_v2,
            url="https://dados.cvm.gov.br/exemplo/dfp_2024_v2.txt",
            publicado_em="2025-06-01", periodo_inicio="2024-01-01", periodo_fim="2024-12-31",
            periodo_tipo="anual", versao_fonte="v2",
        )
        d_outro = doc.diff_versoes(c2, v1_b.id, v2_b.id)
        assert d_outro["diff_hash"] == d1["diff_hash"]
        assert d_outro == d1
    finally:
        c2.close()


# ------------------------------------------------------------------ recusas, lacunas e limites
def test_recusa_emissor_incompativel_periodo_incompativel_e_ordem_invertida(c):
    v_anual_24 = doc.registrar_versao(
        c, emissor="sec:0000789019", documento="10-K-2024", documento_tipo="10-K",
        conteudo=b"Item 1A. Risk Factors\nAnnual risk 2024.\n",
        url="https://www.sec.gov/10k-2024.txt",
        publicado_em="2025-02-15", periodo_inicio="2024-01-01", periodo_fim="2024-12-31", periodo_tipo="anual",
    )
    v_anual_25 = doc.registrar_versao(
        c, emissor="sec:0000789019", documento="10-K-2025", documento_tipo="10-K",
        conteudo=b"Item 1A. Risk Factors\nAnnual risk 2025.\n",
        url="https://www.sec.gov/10k-2025.txt",
        publicado_em="2026-02-15", periodo_inicio="2025-01-01", periodo_fim="2025-12-31", periodo_tipo="anual",
    )
    v_trim_q1 = doc.registrar_versao(
        c, emissor="sec:0000789019", documento="10-Q:Q1-2025", documento_tipo="10-Q",
        conteudo=b"Item 1A. Risk Factors\nQuarterly risk Q1.\n",
        url="https://www.sec.gov/10q-q1.txt",
        publicado_em="2025-05-01", periodo_inicio="2025-01-01", periodo_fim="2025-03-31", periodo_tipo="trimestral",
    )
    v_trim_6m = doc.registrar_versao(
        c, emissor="sec:0000789019", documento="10-Q:6M-2025", documento_tipo="10-Q",
        conteudo=b"Item 1A. Risk Factors\nSix-month YTD risk.\n",
        url="https://www.sec.gov/10q-6m.txt",
        publicado_em="2025-08-01", periodo_inicio="2025-01-01", periodo_fim="2025-06-30", periodo_tipo="trimestral",
    )
    v_cvm = doc.registrar_versao(
        c, emissor="cvm:5410", documento="DFP-2024", documento_tipo="DFP",
        conteudo=b"4. Fatores de Risco\nRisco BR.\n",
        url="https://dados.cvm.gov.br/dfp-2024.txt",
        publicado_em="2025-02-20", periodo_inicio="2024-01-01", periodo_fim="2024-12-31", periodo_tipo="anual",
    )

    # Emissores diferentes
    r_emissor = doc.diff_versoes(c, v_anual_24.id, v_cvm.id)
    assert r_emissor["compativel"] is False
    assert r_emissor["status"] == "emissor_incompativel"
    assert r_emissor["secoes"] == [] and r_emissor["lacunas"]

    # Trimestral vs anual
    r_gran = doc.diff_versoes(c, v_trim_q1.id, v_anual_25.id)
    assert r_gran["compativel"] is False
    assert r_gran["status"] == "periodo_incompativel"
    assert "Granularidade" in r_gran["motivo"] and r_gran["secoes"] == []

    # Durações incompatíveis (90d vs 181d mesmo marcados como trimestral)
    r_dur = doc.diff_versoes(c, v_trim_q1.id, v_trim_6m.id)
    assert r_dur["compativel"] is False
    assert r_dur["status"] == "periodo_incompativel"
    assert "Durações" in r_dur["motivo"]

    # Ordem cronológica invertida (2025 -> 2024)
    r_inv = doc.diff_versoes(c, v_anual_25.id, v_anual_24.id)
    assert r_inv["compativel"] is False
    assert r_inv["status"] == "periodo_incompativel"
    assert "invertida" in r_inv["motivo"]

    # Ordem cronológica invertida no mesmo período (v2 -> v1)
    v_anual_24_v2 = doc.registrar_versao(
        c, emissor="sec:0000789019", documento="10-K-2024", documento_tipo="10-K/A",
        conteudo=b"Item 1A. Risk Factors\nAnnual risk 2024 amended.\n",
        url="https://www.sec.gov/10ka-2024.txt",
        publicado_em="2025-04-10", periodo_inicio="2024-01-01", periodo_fim="2024-12-31", periodo_tipo="anual",
    )
    r_inv_pub = doc.diff_versoes(c, v_anual_24_v2.id, v_anual_24.id)
    assert r_inv_pub["compativel"] is False
    assert r_inv_pub["status"] == "periodo_incompativel"
    assert "invertida" in r_inv_pub["motivo"]

    # Versão inexistente
    r_inex = doc.diff_versoes(c, v_anual_24.id, "dv_nao_existe")
    assert r_inex["compativel"] is False
    assert r_inex["status"] == "versao_inexistente"


def test_recusa_artefato_adulterado_ou_ausente_no_disco(c):
    v1 = doc.registrar_versao(
        c, emissor="cvm:5410", documento="DFP-2024", documento_tipo="DFP",
        conteudo=b"4. Fatores de Risco\nOriginal v1.\n",
        url="https://dados.cvm.gov.br/dfp_v1.txt",
        publicado_em="2025-02-20", periodo_inicio="2024-01-01", periodo_fim="2024-12-31", periodo_tipo="anual",
    )
    v2 = doc.registrar_versao(
        c, emissor="cvm:5410", documento="DFP-2024", documento_tipo="DFP",
        conteudo=b"4. Fatores de Risco\nReapresentado v2.\n",
        url="https://dados.cvm.gov.br/dfp_v2.txt",
        publicado_em="2025-05-20", periodo_inicio="2024-01-01", periodo_fim="2024-12-31", periodo_tipo="anual",
    )

    # Adulteração no disco do artefato v2
    arq_v2 = banco.raiz(criar=False) / "brutos" / v2.artefato_sha256[:2] / v2.artefato_sha256
    arq_v2.write_bytes(b"conteudo adulterado maliciosamente")
    r_adult = doc.diff_versoes(c, v1.id, v2.id)
    assert r_adult["compativel"] is False
    assert r_adult["status"] == "artefato_invalido"
    assert r_adult["secoes"] == []
    assert any("adulterado" in lac for lac in r_adult["lacunas"])

    # Remoção no disco do artefato v1
    arq_v1 = banco.raiz(criar=False) / "brutos" / v1.artefato_sha256[:2] / v1.artefato_sha256
    arq_v1.unlink()
    r_ausente = doc.diff_versoes(c, v1.id, v2.id)
    assert r_ausente["compativel"] is False
    assert r_ausente["status"] == "artefato_invalido"
    assert r_ausente["secoes"] == [] and r_ausente["lacunas"]


def test_max_secoes_registra_secoes_nao_lidas_e_abre_lacuna(c):
    corpo_v1 = (
        b"[p\xc3\xa1gina 1]\n4. Fatores de Risco\nRisco A.\n\n"
        b"[p\xc3\xa1gina 2]\n11. Projecoes\nGuidance 100.\n\n"
        b"[p\xc3\xa1gina 3]\nNota Explicativa 14 - Arrendamentos\nPassivo 50.\n\n"
        b"[p\xc3\xa1gina 4]\nNota Explicativa 20 - Receita por Geografia\nBrasil 70%.\n"
    )
    corpo_v2 = (
        b"[p\xc3\xa1gina 1]\n4. Fatores de Risco\nRisco A revisado.\n\n"
        b"[p\xc3\xa1gina 2]\n11. Projecoes\nGuidance 120.\n\n"
        b"[p\xc3\xa1gina 3]\nNota Explicativa 15 - Arrendamentos\nPassivo 60.\n\n"
        b"[p\xc3\xa1gina 4]\nNota Explicativa 21 - Receita por Geografia\nBrasil 65%.\n"
    )
    v1 = doc.registrar_versao(
        c, emissor="cvm:5410", documento="DFP-2024", documento_tipo="DFP", conteudo=corpo_v1,
        url="https://dados.cvm.gov.br/dfp_24.txt",
        publicado_em="2025-02-20", periodo_inicio="2024-01-01", periodo_fim="2024-12-31", periodo_tipo="anual",
    )
    v2 = doc.registrar_versao(
        c, emissor="cvm:5410", documento="DFP-2025", documento_tipo="DFP", conteudo=corpo_v2,
        url="https://dados.cvm.gov.br/dfp_25.txt",
        publicado_em="2026-02-20", periodo_inicio="2025-01-01", periodo_fim="2025-12-31", periodo_tipo="anual",
    )

    d = doc.diff_versoes(c, v1.id, v2.id, max_secoes=2)
    assert d["compativel"] is True and d["status"] == "ok"
    assert d["resumo"]["secoes_analisadas"] == 2
    assert d["resumo"]["secoes_nao_lidas"] == 2
    assert len(d["secoes"]) == 2
    assert [x["secao_id"] for x in d["secoes_nao_lidas"]] == ["nota:arrendamentos", "nota:receita-por-geografia"]
    assert d["secoes_nao_lidas"][0]["titulo"] == "Nota Explicativa 15 - Arrendamentos"
    assert (d["secoes_nao_lidas"][0]["pagina_inicio"], d["secoes_nao_lidas"][0]["pagina_fim"]) == (3, 3)
    assert any("max_secoes=2" in lac and "nota:arrendamentos" in lac for lac in d["lacunas"])

    # max_secoes=0 registra todas como não lidas sem quebrar
    d0 = doc.diff_versoes(c, v1.id, v2.id, max_secoes=0)
    assert d0["resumo"]["secoes_analisadas"] == 0 and d0["resumo"]["secoes_nao_lidas"] == 4
    with pytest.raises(ValueError):
        doc.diff_versoes(c, v1.id, v2.id, max_secoes=-1)


def test_leitura_e_diff_em_conexao_somente_leitura(c, tmp_path):
    v1 = doc.registrar_versao(
        c, emissor="cvm:5410", documento="DFP-2024", documento_tipo="DFP",
        conteudo=b"## Fatores de Risco\nRisco inicial.\n",
        url="https://dados.cvm.gov.br/ro_v1.txt",
        publicado_em="2025-02-20", periodo_inicio="2024-01-01", periodo_fim="2024-12-31", periodo_tipo="anual",
    )
    v2 = doc.registrar_versao(
        c, emissor="cvm:5410", documento="DFP-2024", documento_tipo="DFP",
        conteudo=b"## Fatores de Risco\nRisco atualizado.\n",
        url="https://dados.cvm.gov.br/ro_v2.txt",
        publicado_em="2025-05-20", periodo_inicio="2024-01-01", periodo_fim="2024-12-31", periodo_tipo="anual",
    )

    pesq_dir = tmp_path / "pesquisa"
    brutos_dir = pesq_dir / "brutos"
    c.close()

    # Torna diretório e banco somente leitura para comprovar leitura pura
    modos_originais: list[tuple[str, int]] = []
    for raiz_walk, dirs, files in os.walk(pesq_dir, topdown=False):
        for nome in files:
            p = os.path.join(raiz_walk, nome)
            modos_originais.append((p, os.stat(p).st_mode))
            os.chmod(p, 0o444)
        for nome in dirs:
            p = os.path.join(raiz_walk, nome)
            modos_originais.append((p, os.stat(p).st_mode))
            os.chmod(p, 0o555)
    modos_originais.append((str(pesq_dir), os.stat(pesq_dir).st_mode))
    os.chmod(pesq_dir, 0o555)
    try:
        c_ro = banco.abrir_leitura()
        assert c_ro is not None
        try:
            versoes = doc.listar_versoes(c_ro, "cvm:5410")
            assert [v.id for v in versoes] == [v1.id, v2.id]
            d = doc.diff_versoes(c_ro, v1.id, v2.id)
            assert d["compativel"] is True and d["secoes"][0]["status"] == "alterada"
            assert brutos_dir.is_dir()
        finally:
            c_ro.close()
    finally:
        for p, modo in reversed(modos_originais):
            os.chmod(p, modo)


def test_bordas_html_quebrado_20f_pdf_multipage_hifenizacao_e_banco_legado(c, tmp_path):
    # 1. HTML identado com quebra de linha no meio de parágrafo não divide prosa em falsa seção,
    #    mas reconhece cabeçalho estrutural multi-linha e Item 3.D de Form 20-F.
    html_20f = (
        b"<html><body>"
        b"<p>\n  Item 3.D.\n  Risk Factors\n</p>"
        b"<p>The company disclosed in\nItem 7. Management's Discussion and Analysis\nthat foreign exchange volatility rose.</p>"
        b"<p>Item 7. Management's Discussion and Analysis</p>"
        b"<p>Consolidated revenue increased 9% in fiscal 2025.</p>"
        b"</body></html>"
    )
    secoes = doc.normalizar_secoes(html_20f, documento_rotulo="20-F")
    assert [s.secao_id for s in secoes] == ["sec:item-3d", "sec:item-7"]
    assert secoes[0].categoria == "riscos"
    assert "Item 7. Management's Discussion and Analysis" in secoes[0].texto_bruto

    # 2. PDF multipágina com mudança isolada na página 3 aponta página 3 exata na prova
    #    e todos os trechos literais conferem contra teses.evidencia.texto_pdf.
    pdf_a = _pdf_multipagina([
        ["Item 1A. Risk Factors", "First page risk paragraph remains unchanged."],
        ["Second page risk paragraph also remains unchanged."],
        ["Third page risk: supplier backlog was 4 weeks in 2024."],
    ])
    pdf_b = _pdf_multipagina([
        ["Item 1A. Risk Factors", "First page risk paragraph remains unchanged."],
        ["Second page risk paragraph also remains unchanged."],
        ["Third page risk: supplier backlog expanded to 12 weeks in 2025."],
    ])
    va = doc.registrar_versao(
        c, emissor="sec:0000789019", documento="10-K-2024", documento_tipo="10-K", conteudo=pdf_a,
        url="https://www.sec.gov/10k_2024.pdf",
        publicado_em="2025-02-15", periodo_inicio="2024-01-01", periodo_fim="2024-12-31", periodo_tipo="anual",
    )
    vb = doc.registrar_versao(
        c, emissor="sec:0000789019", documento="10-K-2025", documento_tipo="10-K", conteudo=pdf_b,
        url="https://www.sec.gov/10k_2025.pdf",
        publicado_em="2026-02-15", periodo_inicio="2025-01-01", periodo_fim="2025-12-31", periodo_tipo="anual",
    )
    d_pdf = doc.diff_versoes(c, va.id, vb.id)
    assert d_pdf["compativel"] is True and len(d_pdf["secoes"]) == 1
    hunk = d_pdf["secoes"][0]["hunks"][0]
    assert hunk["prova_anterior"]["pagina"] == 3
    assert hunk["prova_atual"]["pagina"] == 3
    assert "trecho p. 3" in hunk["prova_atual"]["localizador"]
    assert oficina.localizar(hunk["trecho_anterior"], oficina.texto_pdf(pdf_a))
    assert oficina.localizar(hunk["trecho_atual"], oficina.texto_pdf(pdf_b))
    assert oficina.localizar(hunk["contexto_anterior"], oficina.texto_pdf(pdf_a))
    assert oficina.localizar(hunk["contexto_atual"], oficina.texto_pdf(pdf_b))

    # 3. Diferença puramente tipográfica (hifenização de fim de linha e aspas curvas) -> inalterada
    txt_hifen = "4. Fatores de Risco\nO investi-\nmento em “expansão” cresceu.\n".encode("utf-8")
    txt_limpo = '4. Fatores de Risco\nO investimento em "expansão" cresceu.\n'.encode("utf-8")
    vh1 = doc.registrar_versao(
        c, emissor="cvm:5410", documento="DFP-TIP", documento_tipo="DFP", conteudo=txt_hifen,
        url="https://dados.cvm.gov.br/dfp_t1.txt",
        publicado_em="2025-02-20", periodo_inicio="2024-01-01", periodo_fim="2024-12-31", periodo_tipo="anual",
    )
    vh2 = doc.registrar_versao(
        c, emissor="cvm:5410", documento="DFP-TIP", documento_tipo="DFP", conteudo=txt_limpo,
        url="https://dados.cvm.gov.br/dfp_t2.txt",
        publicado_em="2025-03-01", periodo_inicio="2024-01-01", periodo_fim="2024-12-31", periodo_tipo="anual",
    )
    d_tip = doc.diff_versoes(c, vh1.id, vh2.id)
    assert d_tip["compativel"] is True
    assert d_tip["secoes"][0]["status"] == "inalterada" and d_tip["secoes"][0]["hunks"] == []

    # 4. Banco legado (sem tabela documento_versoes) aberto em modo leitura degrada sem erro
    legado = tmp_path / "legado.sqlite"
    cl = sqlite3.connect(legado)
    cl.execute("CREATE TABLE artefatos (sha256 TEXT PRIMARY KEY)")
    cl.commit()
    cl.close()
    c_leg_ro = banco.abrir_leitura(legado)
    assert c_leg_ro is not None
    try:
        assert doc.listar_versoes(c_leg_ro, "cvm:5410") == []
        assert doc.obter_versao(c_leg_ro, vh1.id) is None
    finally:
        c_leg_ro.close()
