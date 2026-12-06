"""Resolução de documentos e conferência literal sobre bytes endereçados por SHA-256."""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from html.parser import HTMLParser
from urllib.parse import urlsplit

import httpx

from ..pesquisa import artefatos, banco as pesquisa, cvm, sec
from ..teses import evidencia as oficina
from ..teses.modelo import hash_conteudo
from .banco import _home_leitura, abrir_leitura, agora, gravar
from .modelo import DocumentoFRE, DocumentoSEC, Evidencia, EvidenciaEntrada

HOSTS = {
    "sec": {"www.sec.gov", "data.sec.gov"},
    "cvm": {"dados.cvm.gov.br", "www.rad.cvm.gov.br", "www.gov.br"},
    "ri": {"www.weg.net", "api.mziq.com", "s201.q4cdn.com", "www.novonordisk.com"},
}


def evidencia_id(conteudo_sha: str, localizador: str, trecho: str, fato_id: str | None = None) -> str:
    """Id estável da evidência. Fatos da pesquisa não têm trecho e o localizador (arquivo e conta do
    zip anual da CVM) se repete entre trimestres e companhias com o mesmo valor; o fato entra na chave
    para que dois fatos diferentes não colidam."""
    chave = f"{conteudo_sha}|{localizador}|{oficina.normalizar(trecho)}"
    if fato_id:
        chave += f"|fato:{fato_id}"
    return "e" + hashlib.sha256(chave.encode()).hexdigest()[:15]


def tipo_do(bruto: bytes) -> str:
    if bruto.startswith(b"%PDF-"):
        return "pdf"
    if bruto.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<"):
        return "html"
    return "txt"


def extrair_texto(bruto: bytes) -> str:
    tipo = tipo_do(bruto)
    if tipo == "pdf":
        return oficina.texto_pdf(bruto)
    if tipo == "html":
        return oficina.texto_html(bruto)
    return bruto.decode("utf-8-sig", "replace")


def _bruto_oficina(sha: str):
    if not re.fullmatch(r"[a-f0-9]{64}", sha):
        raise ValueError("sha256 inválido")
    pasta = oficina.dir_artefatos()
    candidatos = [pasta / f"{sha}.{ext}" for ext in ("pdf", "html", "txt")]
    caminho = next((p for p in candidatos if p.is_file()), None)
    if caminho is None:
        raise FileNotFoundError(f"artefato ausente na pesquisa e na oficina: {sha}")
    bruto = caminho.read_bytes()
    if hashlib.sha256(bruto).hexdigest() != sha:
        raise ValueError(f"artefato {sha} adulterado na oficina")
    return caminho, bruto


def texto_do(armazem: str, sha: str, cpesq=None) -> str:
    if armazem == "teses":
        _, bruto = _bruto_oficina(sha)
        return extrair_texto(bruto)
    if cpesq is None:
        with closing(abrir_pesquisa()) as c:
            return texto_do(armazem, sha, c)
    return extrair_texto(artefatos.ler(cpesq, sha))


def abrir_pesquisa():
    from .banco import _home_leitura, abrir_leitura

    c = abrir_leitura(_home_leitura() / "pesquisa" / "pesquisa.sqlite")
    if c is None:
        raise FileNotFoundError("cache de pesquisa ausente")
    return c


def conferir_trecho(trecho: str, texto: str, ancora: str | None = None) -> bool:
    # localizar aceita fragmentos vazios e excertos com reticências. Exigimos
    # ao menos uma palavra e um trecho contíguo para sustentar uma relação.
    literal = oficina.normalizar(trecho)
    if not re.search(r"\w", literal):
        return False
    normalizado = oficina.normalizar(texto)
    if ancora:
        # A janela restringe a busca à vizinhança da seção declarada na regra.
        chave = oficina.normalizar(ancora)
        return any(literal in normalizado[m.end():m.end() + 1800]
                   for m in re.finditer(re.escape(chave), normalizado))
    return literal in normalizado and oficina.localizar(trecho, texto)


def contem_numero(trecho: str, valor: float, percentual=False) -> bool:
    sufixo = r"\s*(?:%|percent\b|por cento\b)" if percentual else r"(?!\w|[.,]\d)"
    tokens = re.findall(r"(?<![\w.,+−-])-?\d+(?:[.,]\d+)?" + sufixo, trecho.lower())
    for token in tokens:
        numero = re.match(r"-?\d+(?:[.,]\d+)?", token).group()
        if Decimal(numero.replace(",", ".")) == Decimal(str(valor)):
            return True
    return False


def _obter(c, url, fonte, client=None, *, offline=False, gravacoes=None):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443):
        raise ValueError("a fonte deve usar HTTPS público")
    if offline:
        if gravacoes is not None:
            sha = gravacoes.get(url)
            if sha is None:
                raise FileNotFoundError("Fonte ausente no manifesto da semente.")
            return sha
        row = c.execute(
            "SELECT sha256 FROM artefatos WHERE url=? AND provedor=? AND caminho<>'' "
            "ORDER BY coletado_em DESC, sha256 LIMIT 1", (url, fonte),
        ).fetchone()
        if not row:
            raise FileNotFoundError(f"fonte ausente no cache: {url}")
        return row["sha256"]
    if parsed.hostname not in HOSTS.get(fonte, set()):
        raise ValueError(f"domínio fora das fontes de coleta do terminal: {parsed.hostname}")
    capturas = c.execute("SELECT 1 FROM artefatos WHERE url=? AND tipo LIKE 'recorte/%' LIMIT 1", (url,)).fetchone()
    idade = None if capturas else timedelta(days=1)
    if client is not None:
        return artefatos.obter(c, url, fonte, client=client, max_idade=idade)
    with httpx.Client(timeout=40, follow_redirects=False) as cli:
        return artefatos.obter(c, url, fonte, client=cli, max_idade=idade)


class _Anexos(HTMLParser):
    """Lê as linhas da tabela Document Format Files do índice EDGAR."""

    def __init__(self):
        super().__init__()
        self.linhas = []
        self.celulas = None
        self.texto = None
        self.link = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.celulas, self.link = [], None
        if tag == "td":
            self.texto = []
        if tag == "a" and self.celulas is not None and len(self.celulas) == 2:
            href = dict(attrs).get("href", "")
            self.link = href.removeprefix("/ix?doc=")

    def handle_data(self, data):
        if self.texto is not None:
            self.texto.append(data)

    def handle_endtag(self, tag):
        if tag == "td" and self.texto is not None:
            if self.celulas is not None:
                self.celulas.append("".join(self.texto).strip())
            self.texto = None
        if tag == "tr" and self.celulas is not None:
            if self.link and len(self.celulas) >= 4:
                self.linhas.append((self.celulas[3], self.link))
            self.celulas = None


def resolver_sec(c_pesq, doc: DocumentoSEC, client=None, *, offline=False, gravacoes=None):
    cik = sec.cik10(doc.cik)

    def ler_json(url):
        sha = _obter(c_pesq, url, "sec", client, offline=offline, gravacoes=gravacoes)
        return json.loads(artefatos.ler(c_pesq, sha))

    submissions = sec.SUBMISSIONS.format(cik=cik)
    filings = ler_json(submissions)["filings"]
    ate = doc.ate or date.today()
    campos = ("form", "filingDate", "reportDate", "accessionNumber", "primaryDocument")

    def candidatos(tabela):
        return [
            (date.fromisoformat(entrega), periodo, acc, arquivo)
            for forma, entrega, periodo, acc, arquivo in zip(*(tabela[chave] for chave in campos), strict=True)
            if forma == doc.forma and date.fromisoformat(entrega) <= ate
        ]

    encontrados = candidatos(filings["recent"])
    for arquivo in filings.get("files", []):
        if date.fromisoformat(arquivo["filingFrom"]) > ate:
            continue
        if encontrados and date.fromisoformat(arquivo["filingTo"]) < max(encontrados)[0]:
            continue
        nome = arquivo["name"]
        if not re.fullmatch(r"CIK[0-9]{10}-submissions-[0-9]+\.json", nome):
            raise ValueError("nome de arquivo histórico SEC inválido")
        encontrados.extend(candidatos(ler_json(f"https://data.sec.gov/submissions/{nome}")))
    if not encontrados:
        raise ValueError(f"nenhum {doc.forma} para CIK {cik} até {ate}")
    entrega, periodo, acc, arquivo = max(encontrados)
    if not re.fullmatch(r"\d{10}-\d{2}-\d{6}", acc) or not re.fullmatch(r"[a-zA-Z0-9_.-]+", arquivo):
        raise ValueError("identificador de filing SEC inválido")
    caminho = f"/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/"
    base = "https://www.sec.gov" + caminho
    if doc.anexo:
        sha = _obter(c_pesq, f"{base}{acc}-index.htm", "sec", client, offline=offline, gravacoes=gravacoes)
        indice = _Anexos()
        indice.feed(artefatos.ler(c_pesq, sha).decode("utf-8", "replace"))
        links = [link for tipo, link in indice.linhas if tipo == doc.anexo and link.startswith(caminho)]
        nomes = [link.removeprefix(caminho) for link in links]
        if len(nomes) != 1 or not re.fullmatch(r"[a-zA-Z0-9_.-]+", nomes[0]):
            raise ValueError(f"anexo ausente ou ambíguo: {doc.anexo}")
        arquivo = nomes[0]
    localizador = f"{doc.forma} {acc}" + (f" · {doc.anexo}" if doc.anexo else "")
    return base + arquivo, localizador, entrega, date.fromisoformat(periodo)



def resolver_fre(c_pesq, doc: DocumentoFRE, client=None, *, offline=False, gravacoes=None):
    """Confere objetos de contrato de uma contraparte na versão pública do FRE."""
    sha = _obter(c_pesq, cvm.url("FRE", doc.ano), "cvm", client, offline=offline, gravacoes=gravacoes)
    ate = doc.ate or date.today()
    indice = f"fre_cia_aberta_{doc.ano}.csv"
    membro = f"fre_cia_aberta_transacao_parte_relacionada_{doc.ano}.csv"
    with zipfile.ZipFile(io.BytesIO(artefatos.ler(c_pesq, sha))) as arquivo:
        docs = [row for row in cvm._csv(arquivo, indice)
                if int(row["CD_CVM"]) == int(doc.cd_cvm) and date.fromisoformat(row["DT_RECEB"]) <= ate]
        if not docs:
            raise ValueError(f"FRE de {doc.cd_cvm} ausente até {ate}")
        escolhido = max(docs, key=lambda r: (r["DT_RECEB"], int(r["VERSAO"]), int(r["ID_DOC"])))
        trechos = [r["Objeto_Contrato"] for r in cvm._csv(arquivo, membro)
                   if r["ID_Documento"] == escolhido["ID_DOC"]
                   and oficina.normalizar(r["Parte_Relacionada"]) == oficina.normalizar(doc.parte_relacionada)]
    if not trechos:
        raise ValueError("contraparte ausente na versão selecionada do FRE")
    ref = escolhido["DT_REFER"]
    localizador = (f"{membro} · FRE {ref} v{escolhido['VERSAO']} id {escolhido['ID_DOC']} · "
                   f"Parte_Relacionada={doc.parte_relacionada} · Objeto_Contrato")
    return sha, localizador, date.fromisoformat(escolhido["DT_RECEB"]), date.fromisoformat(ref), trechos


def registrar(c, entrada: EvidenciaEntrada, c_pesq=None, client=None, *, offline=False, gravacoes=None,
              cache_oficina=None) -> Evidencia:
    if c_pesq is None and entrada.sha256 is None:
        abrir = abrir_pesquisa if offline else pesquisa.conectar
        with closing(abrir()) as cp:
            return registrar(c, entrada, cp, client, offline=offline, gravacoes=gravacoes, cache_oficina=cache_oficina)
    if c_pesq is None:
        cp = abrir_leitura(_home_leitura() / "pesquisa" / "pesquisa.sqlite")
        if cp is not None:
            with closing(cp):
                return registrar(c, entrada, cp, client, offline=offline, gravacoes=gravacoes,
                                 cache_oficina=cache_oficina)

    armazem = "pesquisa"
    url = entrada.url
    localizador, publicado, periodo = entrada.localizador, entrada.publicado_em, entrada.as_of
    trechos_fre = None
    if entrada.fato_id:
        fato = c_pesq.execute("SELECT * FROM fatos WHERE id=?", (entrada.fato_id,)).fetchone()
        if fato is None:
            raise KeyError(f"fato inexistente: {entrada.fato_id}")
        sha, armazem = fato["artefato"], "fato"
        publicado, periodo = map(date.fromisoformat, (fato["publicado_em"], fato["fim"]))
        localizador = fato["localizador"]
    elif entrada.documento_sec:
        url, base, publicado, periodo = resolver_sec(c_pesq, entrada.documento_sec, client, offline=offline, gravacoes=gravacoes)
        localizador = f"{base} · {localizador}"
        sha = _obter(c_pesq, url, entrada.fonte, client, offline=offline, gravacoes=gravacoes)
    elif entrada.documento_fre:
        sha, base, publicado, periodo, trechos_fre = resolver_fre(
            c_pesq, entrada.documento_fre, client, offline=offline, gravacoes=gravacoes,
        )
        localizador = f"{base} · {localizador}"
    else:
        sha = entrada.sha256 or _obter(c_pesq, entrada.url, entrada.fonte, client, offline=offline, gravacoes=gravacoes)

    row = c_pesq.execute("SELECT * FROM artefatos WHERE sha256=?", (sha,)).fetchone() if c_pesq else None
    texto_oficina = None
    if row is None and entrada.sha256:
        armazem = "teses"
        chave = (sha, entrada.fonte)
        cache = cache_oficina if cache_oficina is not None else {}
        if chave not in cache:
            caminho, bruto = _bruto_oficina(sha)
            meta_path = caminho.with_suffix(".json")
            meta = json.loads(meta_path.read_text()) if meta_path.is_file() else {}
            row = {"provedor": entrada.fonte, "url": meta.get("url"), "tipo": tipo_do(bruto),
                   "coletado_em": datetime.fromtimestamp(caminho.stat().st_mtime, UTC).isoformat(),
                   "termos": artefatos.TERMOS.get(entrada.fonte, "")}
            cache[chave] = (row, extrair_texto(bruto))
        row, texto_oficina = cache[chave]
        if entrada.fonte in {"sec", "cvm"} and urlsplit(row["url"] or "").hostname not in HOSTS[entrada.fonte]:
            raise ValueError("a URL da oficina não confirma o provedor declarado")
    if row is None:
        raise FileNotFoundError(f"artefato ausente: {sha}")
    if row["provedor"] != entrada.fonte:
        raise ValueError("fonte diverge do provedor do artefato")
    if periodo > publicado and not entrada.documento_fre:
        raise ValueError("as_of não pode ser posterior à publicação")
    # A data, o valor e a proveniência de um fato vêm da pesquisa.
    trecho = "" if entrada.fato_id else entrada.trecho
    if trechos_fre is not None:
        conferido = any(conferir_trecho(trecho, texto, entrada.ancora) for texto in trechos_fre)
    elif trecho:
        texto = texto_oficina if texto_oficina is not None else texto_do(armazem, sha, c_pesq)
        conferido = conferir_trecho(trecho, texto, entrada.ancora)
    else:
        conferido = False
    termos = row["termos"]
    if row["tipo"] and row["tipo"].startswith("recorte/"):
        termos += f" Gravação offline ({row['tipo'].removeprefix('recorte/')}), hash dos bytes gravados."
        localizador += " · recorte gravado"
    item = Evidencia(
        id=evidencia_id(sha, localizador, trecho, entrada.fato_id), fonte=entrada.fonte, url=url or row["url"],
        localizador=localizador, publicado_em=publicado, as_of=periodo,
        coletado_em=datetime.fromisoformat(row["coletado_em"]).astimezone(UTC),
        registrado_em=agora(), conteudo_sha256=sha, armazem=armazem, trecho=trecho,
        trecho_conferido=conferido, fato_id=entrada.fato_id, termos=termos,
    )
    with gravar(c):
        anterior = obter(c, item.id)
        if anterior is not None:
            campos = ("fonte", "url", "publicado_em", "as_of", "armazem", "fato_id")
            if any(getattr(anterior, campo) != getattr(item, campo) for campo in campos):
                raise ValueError("metadados conflitantes para a mesma evidência")
            return anterior
        d = item.model_dump(mode="json")
        c.execute(
            """INSERT INTO evidencias VALUES (
                :id,:fonte,:url,:localizador,:publicado_em,:as_of,:coletado_em,:registrado_em,
                :conteudo_sha256,:armazem,:trecho,:trecho_conferido,:fato_id,:termos)""", d,
        )
    return item


def obter(c, evidencia_id: str) -> Evidencia | None:
    row = c.execute("SELECT * FROM evidencias WHERE id=?", (evidencia_id,)).fetchone()
    return Evidencia.model_validate(dict(row)) if row else None


def contexto(c, evidencia_id: str, folga=300) -> str:
    ev = obter(c, evidencia_id)
    if ev is None or not ev.trecho_conferido:
        return ""
    if ev.fonte == "cvm" and "Objeto_Contrato" in ev.localizador:
        return ev.trecho
    try:
        texto = oficina.normalizar(texto_do(ev.armazem, ev.conteudo_sha256))
    except (FileNotFoundError, KeyError, ValueError):
        return ""
    trecho = oficina.normalizar(ev.trecho)
    i = texto.find(trecho)
    return texto[max(i - folga, 0):i + len(trecho) + folga] if i >= 0 else ""


def registrar_afirmacao(c, afirmacao, autor, c_pesq=None):
    d = afirmacao.model_dump(mode="json")
    d["evidencias"] = sorted(set(d["evidencias"]))
    id_ = "a" + hash_conteudo(d)[:15]
    with gravar(c):
        evs = [obter(c, id_ev) for id_ev in d["evidencias"]]
        if any(ev is None for ev in evs):
            raise ValueError("afirmação aponta para evidência inexistente")
        if afirmacao.tipo == "fato_publicado":
            conferidas = [ev for ev in evs if ev.trecho_conferido or ev.fato_id]
            if not conferidas:
                raise ValueError("fato publicado exige evidência conferida")
            if afirmacao.valor is not None:
                valores = []
                fatos = [ev.fato_id for ev in conferidas if ev.fato_id]
                if fatos:
                    def ler_valores(cp):
                        return [cp.execute("SELECT valor FROM fatos WHERE id=?", (f,)).fetchone() for f in fatos]

                    if c_pesq is None:
                        with closing(abrir_pesquisa()) as cp:
                            valores = ler_valores(cp)
                    else:
                        valores = ler_valores(c_pesq)
                confere_valor = any(row and abs(row["valor"] - afirmacao.valor) <= abs(afirmacao.valor) * .005
                                    for row in valores)
                if not confere_valor and not any(contem_numero(ev.trecho, afirmacao.valor) for ev in conferidas):
                    raise ValueError("valor não encontrado nas evidências do fato")
        c.execute(
            """INSERT OR IGNORE INTO afirmacoes VALUES (
                :id,:sujeito,:tipo,:texto,:valor,:unidade,:metodo,:entradas_sha,:evidencias,:autor,:ts)""",
            d | {"id": id_, "autor": autor, "ts": agora(), "evidencias": json.dumps(d["evidencias"])},
        )
    return id_
