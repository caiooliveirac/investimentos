"""Schema validado (Pydantic) do registro versionado de fontes de gestoras (ADR 004 §2.1)."""

from __future__ import annotations

import re
from collections import Counter
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SLUG_RE = r"^[a-z0-9]+(-[a-z0-9]+)*$"
FONTE_ID_RE = r"^[a-z0-9]+(-[a-z0-9]+)*/[a-z0-9]+(-[a-z0-9]+)*$"

ClasseDocumento = Literal["primaria", "entrevista", "noticia"]
TipoDocumento = Literal["carta", "relatorio", "lamina", "entrevista", "transcricao", "video", "noticia"]
TipoAdaptador = Literal[
    "lista_html",
    "wp_media",
    "wp_posts",
    "rss",
    "json_indice",
    "graphql",
    "url_fixa",
    "sitemap_xml",
    "manual",
]
OrigemData = Literal["pdf_texto", "nome_arquivo", "rotulo_pagina", "api"]
Retencao = Literal["integral", "efemera", "metadados"]
EstadoFonte = Literal["ativa", "pausada", "candidata"]
EstadoPermissao = Literal["verificada", "candidata", "vetada"]
RestricaoTermos = Literal["nenhuma", "sem_redistribuicao", "uso_vedado"]
Mandato = Literal["long_only", "long_bias", "long_short", "macro"]

# Ordem de rigor de retenção e permissão (para validar relaxamento em overlay)
ORDEM_RETENCAO: dict[str, int] = {"metadados": 0, "efemera": 1, "integral": 2}
ORDEM_PERMISSAO: dict[str, int] = {"vetada": 0, "candidata": 1, "verificada": 2}


class Reg(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Origem(Reg):
    tipo: Literal["semente", "descoberta", "overlay"]
    agente: str = Field(min_length=1)
    url_origem: str = Field(min_length=1)
    regra: str = Field(min_length=1)
    data: date


class Autorizacao(Reg):
    por: str = Field(min_length=1)
    em: date
    referencia: str = Field(min_length=1)


class Permissao(Reg):
    estado: EstadoPermissao
    robots_url: str | None = None
    robots_http: int | None = None
    robots_permite_caminho: bool | None = None
    robots_veta_ia: bool = False
    termos_url: str | None = None
    termos_restricao: RestricaoTermos = "nenhuma"
    exige_login: bool = False
    verificado_em: date | None = None
    verificado_por: str | None = None
    autorizacao: Autorizacao | None = None

    @model_validator(mode="after")
    def _coerente(self) -> Permissao:
        if self.estado == "verificada":
            if not (self.verificado_em and self.verificado_por and self.robots_url):
                raise ValueError("permissão verificada exige robots_url, verificado_em e verificado_por")
            if self.robots_permite_caminho is False or self.exige_login:
                raise ValueError("robots veta o caminho ou há login: não pode ser 'verificada'")
            if self.termos_restricao == "uso_vedado" and not self.autorizacao:
                raise ValueError("termos vedam o uso: só com autorização registrada")
        return self


class Limites(Reg):
    intervalo_s: float = Field(5.0, ge=1.0)
    max_docs_rodada: int = Field(5, ge=1, le=50)
    max_bytes: int = Field(40_000_000, ge=1)


class Fonte(Reg):
    id: str = Field(pattern=FONTE_ID_RE)
    gestora: str = Field(pattern=SLUG_RE)
    classe: ClasseDocumento
    tipo_documento: TipoDocumento
    adaptador: TipoAdaptador
    url: str = Field(pattern=r"^https://")
    parametros: dict[str, Any] = Field(default_factory=dict)
    data_ordem: list[OrigemData] = Field(
        default_factory=lambda: ["pdf_texto", "nome_arquivo", "rotulo_pagina", "api"],
        min_length=1,
    )
    permissao: Permissao
    retencao: Retencao
    llm: bool
    limites: Limites = Field(default_factory=Limites)
    frequencia_dias: int | None = Field(None, ge=1)
    backfill_desde: str | None = Field(None, pattern=r"^\d{4}-\d{2}$")
    estado: EstadoFonte
    origem: Origem
    nota: str = ""

    @model_validator(mode="after")
    def _regras(self) -> Fonte:
        if not self.id.startswith(self.gestora + "/"):
            raise ValueError("id da fonte deve começar pelo slug da gestora")
        for chave_rx in ("excluir_url", "padrao_link", "padrao_titulo", "excluir_titulo", "padrao_pdf", "padrao_sitemap"):
            val_rx = self.parametros.get(chave_rx)
            if val_rx is not None:
                if not isinstance(val_rx, str):
                    raise ValueError(f"parâmetro {chave_rx} inválido")
                if val_rx:
                    try:
                        re.compile(val_rx, re.I)
                    except re.error as exc:
                        raise ValueError(f"parâmetro {chave_rx} inválido") from exc
        if "filtro" in self.parametros and self.parametros["filtro"] is not None:
            filtro = self.parametros["filtro"]
            if not isinstance(filtro, dict):
                raise ValueError("parâmetro filtro deve ser um objeto {campo: regex}")
            for k_f, v_f in filtro.items():
                if not isinstance(k_f, str) or not k_f or not isinstance(v_f, str):
                    raise ValueError(f"parâmetro filtro[{k_f!r}] inválido")
                try:
                    re.compile(v_f, re.I)
                except re.error as exc:
                    raise ValueError(f"parâmetro filtro[{k_f!r}] inválido") from exc
        if (metodo := self.parametros.get("metodo")) is not None:
            if not isinstance(metodo, str) or metodo.upper() not in ("GET", "POST"):
                raise ValueError("parâmetro metodo aceita apenas GET ou POST")
        if (corpo := self.parametros.get("corpo_json")) is not None and not isinstance(corpo, (dict, list)):
            raise ValueError("parâmetro corpo_json deve ser um objeto ou lista JSON")
        p = self.permissao
        if self.estado == "ativa" and p.estado != "verificada":
            raise ValueError("fonte ativa exige permissão verificada")
        if p.robots_veta_ia and not p.autorizacao and (self.llm or self.retencao != "metadados"):
            raise ValueError("robots veta agentes de IA: llm=false e retencao=metadados até haver autorização")
        if p.termos_restricao == "sem_redistribuicao" and self.retencao == "integral" and not p.autorizacao:
            raise ValueError("termos vedam reprodução: retencao deve ser efemera ou metadados")
        if self.classe == "noticia" and (self.llm or self.retencao != "metadados"):
            raise ValueError("notícia é pista: só metadados, sem leitura de tese")
        if self.adaptador == "url_fixa" and self.backfill_desde:
            raise ValueError("URL fixa não aceita backfill_desde: o histórico é o snapshot do próprio coletor")
        return self


class Gestora(Reg):
    slug: str = Field(pattern=SLUG_RE)
    nome: str = Field(min_length=1)
    site: str = Field(pattern=r"^https://")
    cnpj_gestora: list[str] = Field(default_factory=list)
    mandato_principal: Mandato
    nomes_radar: list[str] = Field(default_factory=list)
    fontes: list[Fonte] = Field(default_factory=list)
    sem_arquivo: str | None = None

    @model_validator(mode="after")
    def _coerencia_fontes(self) -> Gestora:
        for f in self.fontes:
            if f.gestora != self.slug:
                raise ValueError(f"fonte {f.id} tem gestora={f.gestora!r}, esperado {self.slug!r}")
        if not self.fontes and not self.sem_arquivo:
            raise ValueError(f"{self.slug}: sem fonte e sem justificativa em sem_arquivo")
        return self


class Registro(Reg):
    schema_version: Literal["gestoras-1"] = "gestoras-1"
    gestoras: list[Gestora]

    @model_validator(mode="after")
    def _unicos(self) -> Registro:
        slugs = [g.slug for g in self.gestoras]
        ids = [f.id for g in self.gestoras for f in g.fontes]
        for nome, xs in (("slug", slugs), ("fonte", ids)):
            rep = [k for k, n in Counter(xs).items() if n > 1]
            if rep:
                raise ValueError(f"{nome} repetido: {rep}")
        return self

    def por_slug(self) -> dict[str, Gestora]:
        return {g.slug: g for g in self.gestoras}

    def todas_fontes(self) -> list[Fonte]:
        return [f for g in self.gestoras for f in g.fontes]

    def fonte(self, fonte_id: str) -> Fonte | None:
        return next((f for g in self.gestoras for f in g.fontes if f.id == fonte_id), None)
