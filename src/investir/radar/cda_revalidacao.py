"""Política e proveniência CDA compartilhadas pelo Radar e pela pesquisa.

O HEAD é indício de mudança, nunca prova de igualdade. Mesmo com validadores
iguais, dentro da janela fazemos GET incondicional na cadência configurada.
Não guardamos um histórico point-in-time: o extrato é a versão consultada agora.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta

import httpx

from . import cda

# CVM 175, Anexo I, art. 22 §4º II: até 180 dias de sigilo; nove competências dão folga à publicação/coleta.
JANELA_MESES = 9
FREQUENCIA_DIAS = 7
ROTULO = "Extrato CDA da versão consultada; não point-in-time (não prova o que se sabia à época)."
ROTULO_RECONSTRUIDO = "Extrato CDA reconstruído posteriormente; não point-in-time."
ROTULO_LEGADO = "Extrato CDA legado, data/versão não verificadas; não point-in-time."

# Tabela aditiva nos dois bancos; cda_meses da pesquisa e carteiras do Radar
# continuam compatíveis com as bases existentes. NULL = data/versão legada desconhecida.
SCHEMA = """
CREATE TABLE IF NOT EXISTS cda_extratos (
    periodo TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    bytes_zip INTEGER NOT NULL,
    bytes_blc4 INTEGER NOT NULL,
    assinatura TEXT NOT NULL,
    primeira_extracao TEXT,
    extraido_em TEXT NOT NULL,
    ultima_revalidacao TEXT NOT NULL,
    etag TEXT,
    last_modified TEXT,
    versao INTEGER NOT NULL,
    reconstruido INTEGER NOT NULL,
    completo INTEGER NOT NULL
)
"""


@dataclass(frozen=True)
class Politica:
    janela_meses: int = JANELA_MESES
    frequencia_dias: int = FREQUENCIA_DIAS

    def __post_init__(self):
        if self.janela_meses < 1 or self.frequencia_dias < 1:
            raise ValueError("Janela e frequência CDA devem ser positivas.")

    @classmethod
    def de_config(cls, cfg: dict) -> Politica:
        return cls(int(cfg.get("cda_revalidacao_meses", JANELA_MESES)),
                   int(cfg.get("cda_revalidacao_dias", FREQUENCIA_DIAS)))

    def recentes(self, meses: list[str]) -> set[str]:
        def numero(m):
            return int(m[:4]) * 12 + int(m[4:])
        return {m for m in meses if numero(meses[-1]) - numero(m) < self.janela_meses} if meses else set()


@dataclass(frozen=True)
class Extrato:
    periodo: str
    sha256: str
    bytes_zip: int
    bytes_blc4: int
    assinatura: str
    primeira_extracao: str | None
    extraido_em: str
    ultima_revalidacao: str
    etag: str | None
    last_modified: str | None
    versao: int
    reconstruido: int
    completo: int = 0

    def publico(self, *, revisao: bool = True) -> dict:
        # Metadados HTTP são internos. Itens de Radar congelam a versão usada,
        # não ganham uma nova data só porque o mesmo hash foi conferido de novo.
        out = {"periodo": self.periodo, "sha256": self.sha256, "versao": self.versao,
               "primeira_extracao": self.primeira_extracao, "extraido_em": self.extraido_em,
               "completo": bool(self.completo),
               "reconstruido": bool(self.reconstruido),
               "rotulo": ROTULO_RECONSTRUIDO if self.reconstruido else ROTULO}
        if revisao:
            out["ultima_revalidacao"] = self.ultima_revalidacao
        return out


def preparar(c: sqlite3.Connection) -> None:
    c.execute(SCHEMA)
    c.execute("""CREATE TABLE IF NOT EXISTS cda_versoes (
        periodo TEXT NOT NULL, versao INTEGER NOT NULL, sha256 TEXT NOT NULL,
        assinatura TEXT NOT NULL, extraido_em TEXT, reconstruido INTEGER NOT NULL,
        PRIMARY KEY (periodo, versao)
    )""")


def ler(c: sqlite3.Connection) -> dict[str, Extrato]:
    return {r[0]: Extrato(*r) for r in c.execute("SELECT * FROM cda_extratos")}


def gravar(c: sqlite3.Connection, extrato: Extrato) -> None:
    # Registro de versões sem os ZIPs/posições antigos; não habilita backtest.
    c.execute("INSERT OR IGNORE INTO cda_versoes VALUES (?,?,?,?,?,?)",
              (extrato.periodo, extrato.versao, extrato.sha256, extrato.assinatura,
               extrato.extraido_em, extrato.reconstruido))
    campos = asdict(extrato)
    c.execute(f"INSERT INTO cda_extratos ({','.join(campos)}) VALUES ({','.join('?' for _ in campos)}) "
              f"ON CONFLICT(periodo) DO UPDATE SET "
              + ",".join(f"{k}=excluded.{k}" for k in campos if k != "periodo"),
              tuple(campos.values()))


def assinatura(gestoras: list[dict]) -> str:
    # Versão do parser, além da seleção de fundos. Um hash de arquivo igual
    # não dispensa reextração quando a configuração do extrato muda.
    return hashlib.sha256(json.dumps([gestoras, cda.EXCLUIR, "extrato-v1"], sort_keys=True).encode()).hexdigest()


def url(mes: str) -> str:
    return f"{cda.BASE_URL}cda_fi_{mes}.zip"


def disponiveis(cli: httpx.Client) -> list[str]:
    r = cli.get(cda.BASE_URL)
    r.raise_for_status()
    meses = cda.meses_disponiveis(r.text)
    if not meses:
        raise ValueError("Índice CDA vazio.")
    return meses


def _tamanho(headers: httpx.Headers) -> int | None:
    # Content-Length descreve a representação HTTP, não necessariamente o ZIP.
    if headers.get("content-encoding", "identity") != "identity":
        return None
    try:
        return int(headers["content-length"])
    except (KeyError, ValueError):
        return None


def _mudou(cli: httpx.Client, anterior: Extrato) -> tuple[bool, httpx.Headers]:
    r = cli.head(url(anterior.periodo), headers={"Accept-Encoding": "identity"})
    # Servidores sem HEAD não impedem a conferência periódica dos meses recentes.
    if r.status_code in (405, 501):
        return False, httpx.Headers()
    r.raise_for_status()
    for chave, antigo in (("etag", anterior.etag), ("last-modified", anterior.last_modified)):
        atual = r.headers.get(chave)
        if atual is not None and atual != antigo:
            return True, r.headers
    tamanho = _tamanho(r.headers)
    return tamanho is not None and tamanho != anterior.bytes_zip, r.headers


def revalidar(cli: httpx.Client, mes: str, anterior: Extrato | None, assin: str,
              recente: bool, politica: Politica, agora: datetime, *,
              legado: bool = False, primeira_legada: str | None = None,
              hash_legado: str | None = None, tamanho_legado: int = 0) -> tuple[Extrato, bytes | None]:
    """Retorna a versão candidata e o ZIP se houve GET. Só o consumidor confirma
    essa versão, após validar/extrair todos os arquivos da rodada.
    """
    ts = agora.astimezone(UTC).isoformat(timespec="seconds")
    head = httpx.Headers()
    if anterior and anterior.assinatura == assin:
        vencido = recente and agora - datetime.fromisoformat(anterior.ultima_revalidacao) >= timedelta(days=politica.frequencia_dias)
        if not vencido:
            mudou, head = _mudou(cli, anterior)
            if not mudou:
                return anterior, None
    r = cli.get(url(mes), headers={"Accept-Encoding": "identity", "Cache-Control": "no-cache"})
    r.raise_for_status()
    if r.status_code != 200:
        raise ValueError("CDA sem resposta integral.")
    dados = r.content
    sha = hashlib.sha256(dados).hexdigest()
    tam = _tamanho(r.headers)
    if tam is not None and tam != len(dados):
        raise ValueError("CDA com tamanho HTTP divergente.")
    etag = r.headers.get("etag", head.get("etag"))
    last_modified = r.headers.get("last-modified", head.get("last-modified"))
    if anterior and anterior.sha256 == sha and anterior.assinatura == assin:
        return replace(anterior, ultima_revalidacao=ts, etag=etag or anterior.etag,
                       last_modified=last_modified or anterior.last_modified), dados

    bytes_blc4 = cda.tamanho_blc4(dados)
    if bytes_blc4 <= 0 or bytes_blc4 < 0.5 * (anterior.bytes_blc4 if anterior else tamanho_legado):
        raise ValueError("CDA sem bloco 4 válido ou com contração anômala.")
    return Extrato(mes, sha, len(dados), bytes_blc4, assin,
                   anterior.primeira_extracao if anterior else primeira_legada if legado else ts,
                   ts, ts, etag, last_modified, anterior.versao + 1 if anterior else 2 if hash_legado and hash_legado != sha else 1,
                   int(bool(anterior or legado)), anterior.completo if anterior else 0), dados


def completos(extratos: dict[str, Extrato], anteriores: dict[str, Extrato]) -> dict[str, Extrato]:
    """Mantém o filtro de tamanho das PRs #59/#60.

    A chegada de um mês maior pode revelar que outro ainda era parcial.
    Mas se um arquivo antes completo for *substituído* por um parcial, a
    versão candidata é anômala: não troca nenhum extrato da rodada.
    """
    elegiveis = set(cda.meses_completos({m: e.bytes_blc4 for m, e in extratos.items()}))
    for m, e in extratos.items():
        anterior = anteriores.get(m)
        if anterior and anterior.completo and e.sha256 != anterior.sha256 and m not in elegiveis:
            raise ValueError("Republicação CDA incompleta de mês antes completo.")
    return {m: replace(e, completo=int(m in elegiveis)) for m, e in extratos.items()}


def rotulo_item(it: dict) -> str:
    """Também rotula itens legados e triados sem alterar seu payload original."""
    p = it["payload"]
    if it["tipo"] == "gestora":
        extratos = p.get("extratos", [])
        return (ROTULO_RECONSTRUIDO if any(x.get("reconstruido") for x in extratos) else
                ROTULO if extratos else ROTULO_LEGADO)
    if it["tipo"] == "qualidade" and p.get("conviccao"):
        return p["conviccao"].get("rotulo") or ROTULO_LEGADO
    return ""
