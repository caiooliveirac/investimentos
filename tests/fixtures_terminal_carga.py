"""Dados exclusivamente artificiais para o bootstrap; não contém respostas de rede reais."""

import csv
import hashlib
import io
import json
import zipfile
from pathlib import Path

import httpx

from investir.mercado import base as mercado
from investir.pesquisa import cvm, sec
from investir.terminal import universo

ANO_FCA = 2026
ANO_RECEITA = 2025
UA_FIXTURE = "Pesquisa Fixture operador@invalid.test"
BR = [
    (101, "Farmácia Fictícia", "FARM3", "Farmacêutico e Higiene"),
    (102, "Higiene Fictícia", "HIGE3", "Farmacêutico e Higiene"),
    (103, "Emissor Indefinido", "INCE3", "Farmacêutico e Higiene"),
]
US = [[i, f"Emissor Artificial {i}", f"FAKE{i}", "NYSE"] for i in range(1, 6)]
DOC = "https://www.sec.gov/Archives/edgar/data/1/000000000126000001/doc.htm"


def _csv(campos, linhas):
    out = io.StringIO()
    w = csv.writer(out, delimiter=";")
    w.writerow(campos)
    w.writerows(linhas)
    return out.getvalue().encode("latin-1")


def _cadastro(br):
    return _csv(["CD_CVM", "DENOM_SOCIAL", "CNPJ_CIA", "SETOR_ATIV", "SIT"],
                [(i, nome, f"{i:014d}", setor, "ATIVO") for i, nome, _, setor in br])


def _fca(br):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(f"fca_cia_aberta_valor_mobiliario_{ANO_FCA}.csv", _csv(
            ["Codigo_Negociacao", "Valor_Mobiliario", "Data_Fim_Negociacao", "Mercado", "CNPJ_Companhia"],
            [(ticker, "Ações Ordinárias", "", "Bolsa", f"{i:014d}") for i, _, ticker, _ in br],
        ))
    return out.getvalue()


def mercado_fixture():
    with mercado.abrir() as m:
        m.executemany(
            """INSERT INTO ativos(ticker,classe,nome,setor,atualizado_em)
               VALUES (?,'acao',?,?,'2026-01-01')""",
            [("FARM3", "Farmácia Fictícia", "Medicamentos e Outros Produtos"),
             ("HIGE3", "Higiene Fictícia", "Produtos de Uso Pessoal e de Limpeza")])
        m.execute("""INSERT INTO tecnico(ticker,data,fechamento,pregoes)
                     VALUES ('FARM3','2026-01-01',22,100)""")
    m.close()


def sementes_fixture(pasta: Path):
    pasta.mkdir(parents=True)
    texto = b"Empresa Artificial supplies tablets to Farmacia Ficticia."
    sha = hashlib.sha256(texto).hexdigest()
    (pasta / "recorte.txt").write_bytes(texto)
    (pasta / "manifesto.json.data").write_text(json.dumps([{
        "arquivo": "recorte.txt", "fonte": "sec", "url": DOC, "tipo": "text/plain",
        "coletado_em": "2026-02-01T00:00:00+00:00", "sha256": sha,
    }]))
    tema = "tema:fixture-carga"
    no = "empresa:sec:1"
    (pasta / "fixture.json").write_text(json.dumps({
        "gravacoes": "manifesto.json.data",
        "tema": {"id": tema, "titulo": "Tema artificial", "pergunta": "Qual a exposição?",
                 "mecanismo": "Fornecedores fictícios.", "nos_raiz": [tema]},
        "nos": [{"id": tema, "nome": "Tema artificial", "tipo": "tema"},
                {"id": no, "nome": "Empresa Artificial", "tipo": "empresa", "emissor": "sec:0000000001", "tickers": ["FAKE1"]}],
        "arestas": [{"origem": no, "tipo": "exposto_a", "destino": tema, "evidencias": [
            {"fonte": "sec", "url": DOC, "localizador": "Fixture", "trecho": "Empresa Artificial supplies tablets",
             "publicado_em": "2026-01-01", "as_of": "2025-12-31"}]}],
        "falsificadores": [{"sujeito": f"tema:{tema}", "descricao": "Preço abaixo de 25", "ticker": "FARM3",
                            "medida": {"metrica": "tecnico:fechamento", "operador": "<", "limiar": 25},
                            "checar_ate": "2026-01-01"}],
    }))


class FontesFixture:
    def __init__(self):
        self.respostas = {}
        self.hits = []
        self.br()
        self.us()
        self.frames()
        for i in range(1, 6):
            self.json(sec.SUBMISSIONS.format(cik=f"{i:010d}"), {"cik": str(i), "sic": "2834", "sicDescription": "Artificial"})

    @property
    def fca_url(self):
        return universo.FCA.format(ano=ANO_FCA)

    def br(self, linhas=BR):
        self.respostas[cvm.CADASTRO] = _cadastro(linhas)
        self.respostas[self.fca_url] = _fca(linhas)

    def json(self, url, dado):
        self.respostas[url] = json.dumps(dado).encode()

    def us(self, linhas=US):
        self.json(universo.SEC_TICKERS, {"fields": ["cik", "name", "ticker", "exchange"], "data": linhas})

    def frames(self, ano=ANO_RECEITA, *, valor=1e9, linhas=US):
        for tag in ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax"):
            self.json(sec.FRAMES.format(tag=tag, periodo=f"CY{ano}"),
                      {"tag": tag, "data": [{"cik": r[0], "val": valor, "accn": f"artificial-{r[0]}"} for r in linhas]})

    def responder(self, req):
        url = str(req.url)
        self.hits.append(url)
        assert url in self.respostas, f"Consulta inesperada na fixture: {url}"
        if req.url.host.endswith("sec.gov"):
            assert req.headers["User-Agent"] == UA_FIXTURE
        dado = self.respostas[url]
        if isinstance(dado, int):
            return httpx.Response(dado)
        return httpx.Response(200, content=dado)
