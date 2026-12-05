"""ZIPs CDA SINTÉTICOS e transporte HTTP estritamente offline."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime

import httpx

from investir.radar import cda

GESTORAS = [{"nome": "G1", "padroes": ["^G1 "]}]
INICIO = datetime(2026, 8, 15, 10, tzinfo=UTC)


def zip_cda(mes, posicoes=(), *, sigilo=(), cobertura=22):
    """(fundo, ticker, quantidade, valor); o universo não monitorado dá
    volume realista ao BLC_4 sem interferir no peso da gestora.
    ZIP_STORED e datas fixas permitem mudar conteúdo com o mesmo tamanho.
    """
    colunas = "DENOM_SOCIAL;DT_COMPTC;TP_APLIC;CD_ATIVO;DS_ATIVO;QT_POS_FINAL;VL_MERC_POS_FINAL"
    data = mes[:4] + "-" + mes[4:] + "-28"
    linhas = [colunas] + [f"{f};{data};Ações;{t};{t};{q};{v}" for f, t, q, v in posicoes]
    linhas += [f"FUNDO UNIVERSO {i:03d};{data};Ações;UNIV3;UNIV3;100;1000" for i in range(cobertura)]
    arquivos = {f"cda_fi_BLC_4_{mes}.csv": "\n".join(linhas) + "\n"}
    if sigilo:
        arquivos[f"cda_fi_CONFID_{mes}.csv"] = "DENOM_SOCIAL;DT_COMPTC;TP_APLIC\n" + "\n".join(
            f"{f};{data};Ações" for f in sigilo) + "\n"
    return zip_membros(arquivos)


def zip_membros(arquivos):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for nome, conteudo in arquivos.items():
            z.writestr(zipfile.ZipInfo(nome), conteudo.encode("latin-1"))
    return buffer.getvalue()


def carteira(mes, q=100, v=1000, *, sigilo=False, cobertura=22):
    pos = [("G1 ABERTO FIA", "BASE3", 100, 1000)]
    if not sigilo:
        pos.append(("G1 MASTER FIA", "TEST3", q, v))
    return zip_cda(mes, pos, sigilo=("G1 MASTER FIA",) if sigilo else (), cobertura=cobertura)


class CVMFake:
    def __init__(self, arquivos):
        self.arquivos = dict(arquivos)
        self.validadores = {}
        self.erros = {}
        self.requisicoes = []

    def responder(self, req):
        if str(req.url) == cda.BASE_URL:
            assert req.method == "GET"
            self.requisicoes.append(("GET", "indice"))
            return httpx.Response(200, text="\n".join(f'<a href="cda_fi_{mes}.zip">m</a>' for mes in self.arquivos))
        mes = req.url.path[-10:-4]
        assert str(req.url) == f"{cda.BASE_URL}cda_fi_{mes}.zip", "Rede não simulada"
        assert mes in self.arquivos and req.method in ("HEAD", "GET")
        self.requisicoes.append((req.method, mes))
        if (req.method, mes) in self.erros:
            return httpx.Response(self.erros[(req.method, mes)])
        dados = self.arquivos[mes]
        headers = {"Content-Length": str(len(dados)), **self.validadores.get(mes, {})}
        return httpx.Response(200, headers=headers, content=dados if req.method == "GET" else b"")

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self.responder))

    def gets(self):
        return [m for metodo, m in self.requisicoes if metodo == "GET" and m != "indice"]

    def limpar(self):
        self.requisicoes.clear()


def snapshot(c, tabelas):
    return {t: [tuple(r) for r in c.execute(f"SELECT * FROM {t} ORDER BY 1,2")] for t in tabelas}
