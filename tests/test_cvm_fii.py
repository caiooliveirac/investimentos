"""Informe mensal de FII da CVM. Linhas reais (out/2026) do MXRF11, encurtadas nos campos que não usamos."""

from investir.mercado import base, coletor, cvm_fii

GERAL_H = ("Tipo_Fundo_Classe;CNPJ_Fundo_Classe;Data_Referencia;Versao;Data_Entrega;Nome_Fundo_Classe;Data_Funcionamento;"
           "Publico_Alvo;Codigo_ISIN;Quantidade_Cotas_Emitidas;Fundo_Exclusivo;Cotistas_Vinculo_Familiar;Mandato;"
           "Segmento_Atuacao;Tipo_Gestao")
COMP_H = ("CNPJ_Fundo_Classe;Data_Referencia;Versao;Data_Informacao_Numero_Cotistas;Total_Numero_Cotistas;Valor_Ativo;"
          "Patrimonio_Liquido;Cotas_Emitidas;Valor_Patrimonial_Cotas;Percentual_Dividend_Yield_Mes")
AP_H = ("CNPJ_Fundo_Classe;Data_Referencia;Versao;Total_Investido;Direitos_Bens_Imoveis;FII;"
        "Acoes_Sociedades_Atividades_FII;CRI;CRI_CRA;LCI")

MX, HG, KN, OUTRO = "97.521.225/0001-25", "11.728.688/0001-47", "16.706.958/0001-32", "35.754.164/0001-99"


def arquivos():
    geral = [GERAL_H,
             f"Classe;{MX};2026-09-01;2;x;FII MAXI RENDA RL;2012-04-13;INVESTIDORES EM GERAL;BRMXRFCTF008;1;N;N;;Logística;Ativa",
             f"Classe;{MX};2026-10-01;2;x;FII MAXI RENDA RL;2012-04-13;INVESTIDORES EM GERAL;BRMXRFCTF008;1;N;N;;Logística;Ativa",
             f"Classe;{HG};2026-10-01;1;x;PÁTRIA LOG - FII;2010-05-03;INVESTIDORES EM GERAL;BRHGLGCTF004;1;N;N;;Multicategoria;Ativa",
             f"Classe;{KN};2026-10-01;1;x;KINEA RENDIMENTOS;2012-10-15;INVESTIDORES EM GERAL;BRKNCRCTF000;1;N;N;;Multicategoria;Ativa",
             f"Classe;{OUTRO};2026-10-01;1;x;PÁTRIA LOGÍSTICA FII;2020-01-01;INVESTIDORES EM GERAL;BRPATLCTF003;1;N;N;;Logística;Ativa"]
    comp = [COMP_H]
    for m in range(1, 11):
        comp.append(f"{MX};2026-{m:02d}-01;1;x;1600000;1;1;1;9;0.009")
    comp.append(f"{MX};2026-10-01;2;2026-10-30;1617116;5381681362.95;5197799914.65;567206273;9.163862;0.010443")
    for m in (11, 12):
        comp.append(f"{MX};2025-{m:02d}-01;1;x;1;1;1;1;9;0.01")
    comp.append(f"{HG};2026-10-01;1;x;500000;1;1;1;150;0.007")
    ap = [AP_H,
          f"{MX};2026-10-01;2;4990772687.28;287878537.64;692115016.4;268940901.4;;3741838231.84;0",
          f"{HG};2026-10-01;1;1000;950;0;0;;0;0",
          f"{KN};2026-10-01;1;1000;0;0;0;;980;0",
          f"{OUTRO};2026-10-01;1;1000;400;300;0;;300;0"]
    enc = lambda ls: ("\n".join(ls) + "\n").encode("latin1")  # noqa: E731
    return {"inf_mensal_fii_geral_2026.csv": enc(geral), "inf_mensal_fii_complemento_2026.csv": enc(comp),
            "inf_mensal_fii_ativo_passivo_2026.csv": enc(ap)}


def test_classifica_pela_carteira_e_nao_pelo_segmento_declarado():
    por_isin = {"BRMXRFCTF008": "MXRF11", "BRHGLGCTF004": "HGLG11"}
    raiz = {"MXRF": ["MXRF11"], "HGLG": ["HGLG11"], "KNCR": ["KNCR11"], "PATL": ["PATL11"]}
    regs = {r["ticker"]: r for r in cvm_fii.montar(arquivos(), por_isin, raiz)}
    mx = regs["MXRF11"]
    assert mx["tipo"] == "Papel" and mx["segmento_declarado"] == "Logística" and cvm_fii.subsetor(mx) is None
    assert 0.74 < mx["composicao"]["papel"] < 0.76
    assert mx["cotistas"] == 1617116 and round(mx["vp_cota"], 4) == 9.1639 and mx["data_referencia"] == "2026-10-01"
    assert mx["dy_mensal"] == 0.010443  # versão 2 vence a 1
    assert round(mx["dy_12m"], 6) == round(0.009 * 9 + 0.010443 + 0.02, 6) and mx["meses_dy"] == 12
    assert regs["HGLG11"]["tipo"] == "Tijolo" and cvm_fii.subsetor(regs["HGLG11"]) is None  # "Multicategoria" não vira subsetor
    assert regs["HGLG11"]["dy_12m"] is None  # só 1 mês
    assert regs["KNCR11"]["tipo"] == "Papel"  # sem ISIN no COTAHIST: casa pela raiz
    assert regs["PATL11"]["tipo"] == "Híbrido"


def test_raiz_ambigua_nao_casa():
    assert cvm_fii.ticker_do_isin("BRABCDCTF000", {}, {"ABCD": ["ABCD12", "ABCD13"]}) is None
    assert cvm_fii.ticker_do_isin("BRABCDACNOR0", {}, {"ABCD": ["ABCD11"]}) is None
    assert cvm_fii.ticker_do_isin("BRABCDCTF000", {}, {"ABCD": ["ABCD12", "ABCD11"]}) == "ABCD11"


def test_isin_de_entrega_anterior_e_carteira_zerada_ignorada():
    arq = arquivos()
    geral = arq["inf_mensal_fii_geral_2026.csv"].decode("latin1").replace(
        "2026-10-01;1;x;KINEA RENDIMENTOS;2012-10-15;INVESTIDORES EM GERAL;BRKNCRCTF000",
        "2026-10-01;1;x;KINEA RENDIMENTOS;2012-10-15;INVESTIDORES EM GERAL;")
    geral += f"Classe;{KN};2026-09-01;1;x;KINEA RENDIMENTOS;2012-10-15;INVESTIDORES EM GERAL;BRKNCRCTF000;1;N;N;;Multicategoria;Ativa\n"
    arq["inf_mensal_fii_geral_2026.csv"] = geral.encode("latin1")
    arq["inf_mensal_fii_ativo_passivo_2026.csv"] += f"{KN};2026-11-01;1;0;0;0;0;;0;0\n".encode("latin1")
    regs = {r["ticker"]: r for r in cvm_fii.montar(arq, {}, {"KNCR": ["KNCR11", "KNCR13"]})}
    assert regs["KNCR11"]["tipo"] == "Papel"


def test_legado_do_fundamentus_vira_mesma_taxonomia(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    c = base.abrir()
    for t, s in (("AAAA11", "Títulos e Val. Mob."), ("BBBB11", "Shoppings"), ("CCCC11", "Multicategoria"), ("DDDD11", "Papel")):
        c.execute("INSERT INTO ativos (ticker, classe, setor, atualizado_em) VALUES (?, 'fii', ?, 'x')", (t, s))
    assert cvm_fii.normalizar_legado(c) == 3
    got = {r[0]: (r[1], r[2]) for r in c.execute("SELECT ticker, setor, subsetor FROM ativos")}
    assert got == {"AAAA11": ("Papel", None), "BBBB11": ("Tijolo", "Shoppings"), "CCCC11": (None, None), "DDDD11": ("Papel", None)}


def test_grava_setor_e_fundamentus_nao_sobrescreve(tmp_path, monkeypatch):
    monkeypatch.setenv("INVESTIR_HOME", str(tmp_path))
    c = base.abrir()
    for t, isin in (("MXRF11", "BRMXRFCTF008"), ("HGLG11", "BRHGLGCTF004")):
        c.execute("INSERT INTO ativos (ticker, classe, isin, atualizado_em) VALUES (?, 'fii', ?, 'x')", (t, isin))
    coletor.gravar_fundamentos(c, [{"ticker": "MXRF11", "segmento": "Logística"}], "fii", "2026-12-01")
    assert cvm_fii.gravar(c, cvm_fii.montar(arquivos(), *cvm_fii.indices(c))) == 2
    coletor.gravar_fundamentos(c, [{"ticker": "MXRF11", "segmento": "Logística"}], "fii", "2026-12-02")
    setor = dict(c.execute("SELECT ticker, setor FROM ativos").fetchall())
    assert setor == {"MXRF11": "Papel", "HGLG11": "Tijolo"}
    assert c.execute("SELECT COUNT(*) FROM fundamentos WHERE fonte='cvm-fii'").fetchone()[0] == 2
    assert cvm_fii.vencido(c)
    base.registrar_coleta(c, "cvm-fii", "ok", {})
    assert not cvm_fii.vencido(c)
