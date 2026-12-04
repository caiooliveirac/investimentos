"""Contratos do terminal. Medidas e hashes seguem o contrato da oficina."""

from datetime import date, datetime
from typing import Literal

from pydantic import Field, model_validator

from ..teses.modelo import Medida, Registro

Fonte = Literal["sec", "cvm", "bcb", "fred", "ibge", "anp", "aneel", "comex", "ctgov",
                "openfda", "usaspending", "b3", "ri", "imprensa", "manual"]
TipoNo = Literal["empresa", "produto", "insumo", "tema"]
TipoAresta = Literal["fornecedor", "cliente", "concorrente", "gargalo", "insumo", "exposto_a"]
Sha = r"^[a-f0-9]{64}$"


class DocumentoSEC(Registro):
    cik: str = Field(pattern=r"^\d{1,10}$")
    forma: Literal["10-K", "20-F", "10-Q", "8-K", "40-F"]
    ate: date | None = None
    anexo: str | None = None


class DocumentoFRE(Registro):
    cd_cvm: str = Field(pattern=r"^\d{1,6}$")
    ano: int = Field(ge=2010, le=2100)
    ate: date | None = None
    parte_relacionada: str = Field(min_length=1, max_length=250)


class EvidenciaEntrada(Registro):
    fonte: Fonte
    url: str | None = None
    documento_sec: DocumentoSEC | None = None
    documento_fre: DocumentoFRE | None = None
    sha256: str | None = Field(None, pattern=Sha)
    fato_id: str | None = None
    localizador: str = Field(min_length=1)
    publicado_em: date | None = None
    as_of: date | None = None
    trecho: str = Field("", max_length=1200)
    ancora: str | None = Field(None, min_length=1, max_length=160)

    @model_validator(mode="after")
    def origem_e_datas(self):
        if sum(map(bool, (self.url, self.documento_sec, self.documento_fre, self.sha256, self.fato_id))) != 1:
            raise ValueError("informe uma origem: URL, documento SEC/FRE, sha256 ou fato")
        if self.documento_sec and self.fonte != "sec":
            raise ValueError("documento SEC exige fonte sec")
        if self.documento_fre and self.fonte != "cvm":
            raise ValueError("documento FRE exige fonte cvm")
        if not (self.documento_sec or self.documento_fre or self.fato_id) and not (self.publicado_em and self.as_of):
            raise ValueError("publicado_em e as_of são obrigatórios para URL ou sha256")
        if not (self.trecho or self.fato_id):
            raise ValueError("informe o trecho literal")
        return self


class Evidencia(Registro):
    id: str
    fonte: Fonte
    url: str | None
    localizador: str
    publicado_em: date
    as_of: date
    coletado_em: datetime
    registrado_em: datetime
    conteudo_sha256: str = Field(pattern=Sha)
    armazem: Literal["pesquisa", "teses", "fato"]
    trecho: str = Field(max_length=1200)
    trecho_conferido: bool
    fato_id: str | None
    termos: str


class Afirmacao(Registro):
    sujeito: str = Field(min_length=1)
    tipo: Literal["fato_publicado", "calculo", "estimativa", "inferencia"]
    texto: str = Field(min_length=1)
    valor: float | None = Field(None, allow_inf_nan=False)
    unidade: str | None = None
    metodo: str | None = None
    entradas_sha: str | None = Field(None, pattern=Sha)
    evidencias: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validar_tipo(self):
        if self.tipo == "inferencia" and self.valor is not None:
            raise ValueError("inferência não tem valor numérico")
        if self.tipo == "calculo" and not (self.metodo and self.entradas_sha):
            raise ValueError("cálculo exige método e hash das entradas")
        if self.tipo == "fato_publicado" and not self.evidencias:
            raise ValueError("fato publicado exige evidência")
        return self


class Lacuna(Registro):
    sujeito: str = Field(min_length=1)
    pergunta: str = Field(min_length=1)
    por_que_importa: str = Field(min_length=1)
    fonte_candidata: Fonte | Literal["sem_fonte_gratuita"] | None = None


class Falsificador(Registro):
    sujeito: str = Field(min_length=1)
    descricao: str = Field(min_length=1)
    medida: Medida
    ticker: str | None = None
    emissor: str | None = None
    checar_ate: date


class No(Registro):
    id: str = Field(pattern=r"^(empresa:(cvm|sec|ext|anon):[a-z0-9.-]+|(produto|insumo|tema):[a-z0-9-]+)$")
    tipo: TipoNo
    nome: str = Field(min_length=1)
    pais: str | None = None
    emissor: str | None = None
    tickers: list[str] = Field(default_factory=list)
    apelidos: list[str] = Field(default_factory=list)
    descricao: str = ""

    @model_validator(mode="after")
    def prefixo(self):
        if self.id.split(":")[0] != self.tipo:
            raise ValueError("prefixo do nó deve corresponder ao tipo")
        return self


class ArestaEntrada(Registro):
    origem: str
    tipo: TipoAresta
    destino: str
    evidencias: list[EvidenciaEntrada] = Field(min_length=1)
    exposicao_pct: float | None = Field(None, ge=0, le=100)
    exposicao_base: Literal["receita_origem", "receita_destino", "custo_destino", "capacidade_global"] | None = None
    exposicao_evidencia: int | None = None
    nota: str = ""

    @model_validator(mode="after")
    def pontas(self):
        if self.origem == self.destino:
            raise ValueError("a aresta exige dois nós distintos")
        return self


class TemaEconomico(Registro):
    id: str = Field(pattern=r"^tema:[a-z0-9-]+$")
    titulo: str = Field(min_length=1)
    pergunta: str = Field(min_length=1)
    mecanismo: str = Field(min_length=1)
    nos_raiz: list[str] = Field(min_length=1)
    afirmacoes: list[str] = Field(default_factory=list)
    falsificadores: list[str] = Field(default_factory=list)
    lacunas: list[str] = Field(default_factory=list)
    teses_guiadas: list[int] = Field(default_factory=list)
    horizonte_meses: int = Field(24, ge=1, le=120)


class Semente(Registro):
    tema: TemaEconomico
    nos: list[No]
    arestas: list[ArestaEntrada]
    falsificadores: list[Falsificador] = Field(default_factory=list)
    lacunas: list[Lacuna] = Field(default_factory=list)
    gravacoes: str | None = None
