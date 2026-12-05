"""Protótipo descartável da ADR 004 (issue #44): o schema do registro de fontes aguenta as 32 gestoras da t2?

Não é código de produção e não deve ser importado por `src/`. Converte o rascunho da t2
(`docs/evidencias/issue-38/fontes-candidatas.json`) para o schema proposto na ADR 004, valida com pydantic
e imprime o que cada regra de permissão decide. Não acessa a rede.

Uso: uv run --no-sync python docs/evidencias/issue-44/prototipo-registro.py
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

RAIZ = Path(__file__).resolve().parents[3]
T2 = RAIZ / "docs/evidencias/issue-38/fontes-candidatas.json"

Slug = r"^[a-z0-9]+(-[a-z0-9]+)*$"


class Reg(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Origem(Reg):
    tipo: Literal["semente", "descoberta", "overlay"]
    agente: str = Field(min_length=1)  # "humano:t2", "descoberta:deterministico", "descoberta:llm:<modelo>"
    url_origem: str = Field(min_length=1)  # onde a URL foi vista
    regra: str = Field(min_length=1)  # regra que a encontrou
    data: date


class Autorizacao(Reg):
    por: str = Field(min_length=1)
    em: date
    referencia: str = Field(min_length=1)  # onde está a autorização (e-mail arquivado, issue); nunca o conteúdo


class Permissao(Reg):
    estado: Literal["verificada", "candidata", "vetada"]
    robots_url: str | None = None
    robots_http: int | None = None
    robots_permite_caminho: bool | None = None
    robots_veta_ia: bool = False  # veto a ClaudeBot/GPTBot/anthropic-ai... no caminho da fonte
    termos_url: str | None = None
    termos_restricao: Literal["nenhuma", "sem_redistribuicao", "uso_vedado"] = "nenhuma"
    exige_login: bool = False
    verificado_em: date | None = None
    verificado_por: str | None = None
    autorizacao: Autorizacao | None = None

    @model_validator(mode="after")
    def _coerente(self):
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
    id: str = Field(pattern=r"^[a-z0-9-]+/[a-z0-9-]+$")  # "<gestora>/<nome>"
    gestora: str = Field(pattern=Slug)
    classe: Literal["primaria", "entrevista", "noticia"]
    tipo_documento: Literal["carta", "relatorio", "lamina", "entrevista", "transcricao", "video", "noticia"]
    adaptador: Literal["lista_html", "wp_media", "wp_posts", "rss", "json_indice", "graphql", "url_fixa", "manual"]
    url: str = Field(pattern=r"^https://")
    parametros: dict = Field(default_factory=dict)
    data_ordem: list[Literal["pdf_texto", "nome_arquivo", "rotulo_pagina", "api"]] = Field(min_length=1)
    permissao: Permissao
    retencao: Literal["integral", "efemera", "metadados"]
    llm: bool
    limites: Limites = Field(default_factory=Limites)
    frequencia_dias: int | None = Field(None, ge=1)  # intervalo esperado entre documentos (freshness)
    backfill_desde: str | None = Field(None, pattern=r"^\d{4}-\d{2}$")
    estado: Literal["ativa", "pausada", "candidata"]
    origem: Origem
    nota: str = ""

    @model_validator(mode="after")
    def _regras(self):
        if not self.id.startswith(self.gestora + "/"):
            raise ValueError("id da fonte começa pelo slug da gestora")
        p = self.permissao
        if self.estado == "ativa" and p.estado != "verificada":
            raise ValueError("fonte ativa exige permissão verificada")
        if p.robots_veta_ia and not p.autorizacao and (self.llm or self.retencao != "metadados"):
            raise ValueError("robots veta agentes de IA: llm=false e retencao=metadados até haver autorização")
        if p.termos_restricao == "sem_redistribuicao" and self.retencao == "integral" and not p.autorizacao:
            raise ValueError("termos vedam reprodução: retencao efemera ou metadados")
        if self.classe == "noticia" and (self.llm or self.retencao != "metadados"):
            raise ValueError("notícia é pista: só metadados, sem leitura de tese")
        if self.adaptador == "url_fixa" and self.backfill_desde:
            raise ValueError("URL fixa não tem backfill: o histórico é o snapshot do próprio coletor")
        return self


class Gestora(Reg):
    slug: str = Field(pattern=Slug)
    nome: str = Field(min_length=1)
    site: str = Field(pattern=r"^https://")
    cnpj_gestora: list[str] = Field(default_factory=list)
    mandato_principal: Literal["long_only", "long_bias", "long_short", "macro"]
    nomes_radar: list[str] = Field(default_factory=list)  # nome em padrao.json (CDA) para cruzar posição divulgada
    fontes: list[Fonte] = Field(default_factory=list)
    sem_arquivo: str | None = None  # justificativa individual quando não há fonte coletável


class Registro(Reg):
    schema_version: Literal["gestoras-1"] = "gestoras-1"
    gestoras: list[Gestora]

    @model_validator(mode="after")
    def _unicos(self):
        slugs = [g.slug for g in self.gestoras]
        ids = [f.id for g in self.gestoras for f in g.fontes]
        for nome, xs in (("slug", slugs), ("fonte", ids)):
            rep = [k for k, n in Counter(xs).items() if n > 1]
            if rep:
                raise ValueError(f"{nome} repetido: {rep}")
        for g in self.gestoras:
            if not g.fontes and not g.sem_arquivo:
                raise ValueError(f"{g.slug}: sem fonte e sem justificativa")
        return self


# ---------------------------------------------------------------- conversão do rascunho da t2
ADAPTADOR = {"lista HTML": "lista_html", "WordPress/RSS": "wp_media", "JS": "json_indice", "outro": "url_fixa"}
MANDATO = {"long only": "long_only", "long bias": "long_bias", "macro": "macro", "long short": "long_short"}
SEM_REDISTRIBUICAO = {"sharp", "alaska", "perfin", "tarpon"}  # t2-fontes.md, "Política de coleta aplicada"
URL_FIXA = {"real-investor", "constellation", "spx", "arx", "tarpon", "tempo", "truxt"}  # t2, achado técnico 2


def converter(g: dict) -> dict:
    slug, status = g["slug"], g["status"]
    robots = g.get("robots") or {}
    veta_ia = slug == "dynamo"  # docs/evidencias/issue-38/robots/dynamo.txt
    uso_vedado = slug == "opportunity"
    fontes = []
    if status != "sem_arquivo":
        for i, u in enumerate(g["urls_cartas"][:1]):
            url = u["url"].replace("http://", "https://")
            restr = "uso_vedado" if uso_vedado else "sem_redistribuicao" if slug in SEM_REDISTRIBUICAO else "nenhuma"
            vetada = uso_vedado
            adapt = "url_fixa" if slug in URL_FIXA else ADAPTADOR[g["tipo_pagina"]]
            fontes.append({
                "id": f"{slug}/cartas" if i == 0 else f"{slug}/cartas-{i + 1}",
                "gestora": slug, "classe": "primaria",
                "tipo_documento": "relatorio" if adapt == "url_fixa" else "carta",
                "adaptador": adapt, "url": url,
                "data_ordem": ["pdf_texto", "nome_arquivo", "rotulo_pagina"],
                "permissao": {
                    "estado": "vetada" if vetada else "verificada",
                    "robots_url": robots.get("url") or g["site"].rstrip("/") + "/robots.txt",
                    "robots_http": robots.get("http"),
                    "robots_permite_caminho": robots.get("permite_caminho_cartas"),
                    "robots_veta_ia": veta_ia, "termos_url": (g.get("termos") or {}).get("url"),
                    "termos_restricao": restr, "exige_login": False,
                    "verificado_em": g["consultado_em"], "verificado_por": "humano:t2 (#40)",
                },
                "retencao": "metadados" if (veta_ia or vetada) else "efemera" if restr == "sem_redistribuicao" else "integral",
                "llm": not (veta_ia or vetada),
                "backfill_desde": None if adapt == "url_fixa" else "2021-12",
                "estado": "pausada" if vetada else "ativa",
                "origem": {"tipo": "semente", "agente": "humano:t2 (#40)", "url_origem": g["site"],
                           "regra": "mapa_t2", "data": g["consultado_em"]},
            })
    return {
        "slug": slug, "nome": g["nome"], "site": g["site"].replace("http://", "https://"),
        "cnpj_gestora": [], "mandato_principal": MANDATO[g["mandato_principal"]],
        "fontes": fontes, "sem_arquivo": g["justificativa"] if not fontes else None,
    }


def main() -> int:
    t2 = json.loads(T2.read_text())
    bruto = {"gestoras": [converter(g) for g in t2["gestoras"]]}
    reg = Registro.model_validate(bruto)
    fontes = [f for g in reg.gestoras for f in g.fontes]
    print(f"gestoras: {len(reg.gestoras)} · fontes: {len(fontes)} · sem arquivo: "
          f"{sorted(g.slug for g in reg.gestoras if not g.fontes)}")
    print("estado:", dict(Counter(f.estado for f in fontes)))
    print("retencao:", dict(Counter(f.retencao for f in fontes)))
    print("llm=false:", sorted(f.gestora for f in fontes if not f.llm))
    print("adaptador:", dict(Counter(f.adaptador for f in fontes)))
    print("mandato:", dict(Counter(g.mandato_principal for g in reg.gestoras)))

    # As regras recusam o que a ADR proíbe?
    casos = {
        "Dynamo com leitura por LLM": ("dynamo", {"llm": True}),
        "Sharp com cópia integral": ("sharp", {"retencao": "integral"}),
        "Fonte ativa sem permissão verificada": ("guepardo", {"permissao.estado": "candidata"}),
        "URL fixa com backfill": ("constellation", {"backfill_desde": "2021-12"}),
    }
    falhas = 0
    for nome, (slug, mud) in casos.items():
        d = json.loads(json.dumps(next(g for g in bruto["gestoras"] if g["slug"] == slug), default=str))
        for k, v in mud.items():
            alvo = d["fontes"][0]
            *caminho, ultimo = k.split(".")
            for p in caminho:
                alvo = alvo[p]
            alvo[ultimo] = v
        try:
            Gestora.model_validate(d)
            print(f"FALHOU (aceitou): {nome}")
            falhas += 1
        except ValueError as e:
            print(f"recusado como esperado: {nome} -> {next((x.strip() for x in str(e).splitlines() if "Value error" in x), str(e))[:150]}")
    exemplo = next(g for g in reg.gestoras if g.slug == "guepardo")
    (Path(__file__).parent / "registro-exemplo.json").write_text(
        json.dumps({"schema_version": "gestoras-1", "gestoras": [
            json.loads(g.model_dump_json()) for g in reg.gestoras if g.slug in {"guepardo", "dynamo", "sharp", "tempo"}
        ]}, ensure_ascii=False, indent=2) + "\n")
    print("exemplo gravado: registro-exemplo.json ·", exemplo.fontes[0].id)
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
