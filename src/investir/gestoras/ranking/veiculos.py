"""Registro versionado de veículos, estratégias, mandatos e eventos de equipe (ADR 004 §4.2).

Unidade de análise:
  série = (cnpj_classe 14 dígitos, id_subclasse ou '')
  identificador persistido: "<cnpj_classe>:<id_subclasse>"

O veículo nunca troca de série automaticamente. Sucessão entre CNPJs ou subclasses exige
`antecessora` e `antecessora_fonte` (URL pública) declarados em `veiculos.json`.
"""

from __future__ import annotations

import hashlib
import json
import re
from importlib.resources import files
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Mandato = Literal["long_only", "long_bias", "long_short", "macro"]
BenchmarkCodigo = Literal["IBOV", "SMLL", "IDIV", "CDI"]
Papel = Literal["master", "feeder", "independente"]

BENCHMARK_PADRAO: dict[str, str] = {
    "long_only": "IBOV",
    "long_bias": "IBOV",
    "long_short": "CDI",
    "macro": "CDI",
}

MANDATOS_BOLSA = frozenset({"long_only", "long_bias"})
MANDATOS_CDI = frozenset({"long_short", "macro"})


def so_digitos(s: str | None) -> str:
    return re.sub(r"\D", "", s or "")


def veiculo_id(cnpj_classe: str, id_subclasse: str = "") -> str:
    c = so_digitos(cnpj_classe)
    if len(c) != 14:
        raise ValueError(f"CNPJ de classe inválido (esperado 14 dígitos): {cnpj_classe!r}")
    return f"{c}:{(id_subclasse or '').strip()}"


class VeiculoDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cnpj_classe: str
    id_subclasse: str = ""
    papel: Papel
    master: str | None = None
    referencia: bool = False
    referencia_motivo: str | None = None
    antecessora: str | None = None
    antecessora_fonte: str | None = None
    nome: str | None = None
    publico_alvo: str | None = None
    restrito: bool = False

    @field_validator("cnpj_classe")
    @classmethod
    def _val_cnpj(cls, v: str) -> str:
        d = so_digitos(v)
        if len(d) != 14:
            raise ValueError(f"cnpj_classe deve ter 14 dígitos: {v!r}")
        return d

    @field_validator("master")
    @classmethod
    def _val_master(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        d = so_digitos(v)
        if len(d) != 14:
            raise ValueError(f"master deve ter 14 dígitos: {v!r}")
        return d

    @field_validator("id_subclasse")
    @classmethod
    def _val_sub(cls, v: str) -> str:
        return (v or "").strip()

    @model_validator(mode="after")
    def _regras(self) -> "VeiculoDef":
        if self.referencia and self.papel == "master":
            raise ValueError("veículo master não pode ser veículo de referência (ADR 004 §4.2)")
        if self.referencia and not (self.referencia_motivo or "").strip():
            raise ValueError("referencia=true exige referencia_motivo preenchido")
        if self.antecessora and not (self.antecessora_fonte or "").strip():
            raise ValueError("antecessora exige antecessora_fonte (URL pública) preenchida")
        if self.antecessora:
            partes = self.antecessora.split(":", 1)
            if len(so_digitos(partes[0])) != 14:
                raise ValueError(f"antecessora inválida: {self.antecessora!r}")
        return self

    @property
    def id(self) -> str:
        return veiculo_id(self.cnpj_classe, self.id_subclasse)


class EstrategiaDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    gestora: str
    nome: str
    mandato: Mandato
    benchmark: BenchmarkCodigo
    mandato_fonte: str
    mandato_inferido: bool = True
    mandato_principal: bool = False
    benchmark_regulamento: str | None = None
    veiculos: list[VeiculoDef] = Field(min_length=1)

    @model_validator(mode="after")
    def _regras(self) -> "EstrategiaDef":
        if not self.id.startswith(f"{self.gestora}/"):
            raise ValueError(f"estratégia {self.id!r} deve começar por '{self.gestora}/'")
        if self.mandato == "macro" and self.benchmark != "CDI":
            raise ValueError(f"estratégia macro {self.id!r} nunca usa benchmark de bolsa ({self.benchmark})")
        if self.mandato == "long_short" and self.benchmark != "CDI":
            raise ValueError(f"estratégia long_short {self.id!r} usa CDI como benchmark principal ({self.benchmark})")
        if self.mandato in MANDATOS_BOLSA and self.benchmark == "CDI":
            raise ValueError(f"estratégia {self.mandato} {self.id!r} não usa CDI como benchmark principal")
        refs = [v for v in self.veiculos if v.referencia]
        if len(refs) > 1:
            raise ValueError(f"estratégia {self.id!r} tem mais de um veículo marcado como referencia")
        ids = [v.id for v in self.veiculos]
        if len(ids) != len(set(ids)):
            raise ValueError(f"veículos duplicados na estratégia {self.id!r}")
        return self


class EventoEquipeDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gestora: str
    data: str  # AAAA-MM-DD, AAAA-MM, AAAA ou "desconhecida"
    precisao: Literal["dia", "mes", "ano", "desconhecida"]
    evento: str
    url: str
    fonte_tipo: Literal["oficial", "noticia", "entrevista"]
    confirmado: bool = False


class GestorCadastroDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str
    nome: str
    cnpjs_gestor: list[str] = Field(min_length=1)
    mandato_principal: Mandato

    @field_validator("cnpjs_gestor")
    @classmethod
    def _val_cnpjs(cls, vs: list[str]) -> list[str]:
        out = []
        for v in vs:
            d = so_digitos(v)
            if len(d) != 14:
                raise ValueError(f"CNPJ de gestor inválido: {v!r}")
            out.append(d)
        return out


class VeiculosRegistro(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["veiculos-1"] = "veiculos-1"
    gestores: list[GestorCadastroDef] = Field(default_factory=list)
    estrategias: list[EstrategiaDef] = Field(default_factory=list)
    eventos_equipe: list[EventoEquipeDef] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unicos(self) -> "VeiculosRegistro":
        eids = [e.id for e in self.estrategias]
        if len(eids) != len(set(eids)):
            raise ValueError("ids de estratégia duplicados em veiculos.json")
        vids = [v.id for e in self.estrategias for v in e.veiculos]
        if len(vids) != len(set(vids)):
            dups = sorted({x for x in vids if vids.count(x) > 1})
            raise ValueError(f"veículos repetidos entre estratégias: {dups}")
        slugs = [g.slug for g in self.gestores]
        if len(slugs) != len(set(slugs)):
            raise ValueError("slugs de gestores duplicados em veiculos.json")
        return self


def caminho_padrao() -> Path:
    return Path(str(files("investir.gestoras.ranking") / "veiculos.json"))


def carregar_modelo(caminho: Path | None = None) -> VeiculosRegistro:
    if caminho is not None:
        raw = caminho.read_text(encoding="utf-8")
    else:
        raw = (files("investir.gestoras.ranking") / "veiculos.json").read_text(encoding="utf-8")
    return VeiculosRegistro.model_validate_json(raw)


def carregar_veiculos(caminho: Path | None = None) -> dict:
    """Lê e valida veiculos.json; devolve dicionário normalizado (contrato ADR 004 §4.8)."""
    reg = carregar_modelo(caminho)
    return reg.model_dump(mode="json")


def sha_veiculos(caminho: Path | None = None) -> str:
    dados = carregar_veiculos(caminho)
    canon = json.dumps(dados, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canon).hexdigest()


def escolher_referencia(
    candidatos: list[dict],
) -> tuple[str | None, str]:
    """Escolhe deterministicamente o veículo de referência de uma estratégia (ADR 004 §4.2).

    Cada candidato é um dict com:
      id, papel, referencia, referencia_motivo, restrito (bool), publico_alvo, nome,
      inicio_cadastro (str|None), mediana_cotistas_12m (float|None).

    Regra:
      1. Se um candidato está marcado com referencia=True (e papel != 'master'), usa ele.
      2. Caso contrário, entre papel in {'feeder', 'independente'}, não restrito, fora previdência/exclusivo/profissional:
         ordena pelo início mais antigo; empate pela maior mediana de cotistas nos últimos 12m; empate por id.
      3. Se só houver veículo restrito/profissional entre feeders/independentes, não promove master;
         devolve None com motivo.
    """
    fixos = [c for c in candidatos if c.get("referencia") and c.get("papel") != "master"]
    if fixos:
        c = fixos[0]
        motivo = c.get("referencia_motivo") or "fixado em veiculos.json"
        return c["id"], f"fixo: {motivo}"

    def _aberto(c: dict) -> bool:
        if c.get("papel") not in ("feeder", "independente"):
            return False
        if c.get("restrito"):
            return False
        pub = (c.get("publico_alvo") or "").lower()
        if "profissional" in pub or "exclusivo" in pub:
            return False
        nome = (c.get("nome") or "").upper()
        if any(k in nome for k in ("PREV", "FIFE", "EXCLUSIVO")):
            return False
        return True

    elegiveis = [c for c in candidatos if _aberto(c)]
    if not elegiveis:
        return None, "sem_veiculo_aberto_ao_investidor"

    def _chave(c: dict) -> tuple:
        ini = c.get("inicio_cadastro") or "9999-99-99"
        cot = c.get("mediana_cotistas_12m")
        cot_ord = -(cot if cot is not None else -1.0)
        return (ini, cot_ord, c["id"])

    escolhido = min(elegiveis, key=_chave)
    return escolhido["id"], "deterministico: mais antigo aberto (empate: mediana cotistas 12m)"
