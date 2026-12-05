"""Banco do radar (SQLite, WAL): ideias vindas de fontes externas, triagem e ações do jogo.

É um banco de triagem, portanto mutável, separado da memória só de acréscimo. Quando uma ideia vira
tese, a tese vai para a memória (server.registrar_tese com `origem`), e aqui só fica o vínculo.

Fica em $INVESTIR_HOME/radar/radar.sqlite (diretório próprio para o painel poder gravar a triagem
sem ganhar escrita no resto de $INVESTIR_HOME).
"""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from .. import config

TIPOS = {
    "gestora": "Gestora",  # carteira mensal de fundo brasileiro (CVM CDA)
    "guru": "Guru",  # 13F de investidor americano (SEC)
    "fato": "Fato relevante",  # CVM IPE, via mercado.noticias
    "insider": "Administradores",  # negociação de administradores (CVM IPE)
    "carta": "Carta",  # carta de gestora, memo, análise publicada (RSS ou página)
    "mercado": "Mercado",  # anomalia de preço/volume no mercado.sqlite
    "discussao": "Discussão",  # Bluesky e YouTube citando o papel
    "manual": "Você",  # tweet, artigo ou dica registrada à mão pelo Claude
    "qualidade": "Qualidade a preço",  # triagem da pesquisa: qualidade, retorno implícito e convicção de gestoras
    "analise": "Casa de análise",  # recomendação, preço-alvo ou carteira de banco/corretora/research
}
ESTADOS = ("novo", "guardado", "descartado", "promovido")

SCHEMA = """
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS itens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chave TEXT NOT NULL UNIQUE,        -- deduplicação (fonte + identificador estável)
    tipo TEXT NOT NULL,
    fonte TEXT NOT NULL,               -- quem disse: "Dynamo", "Berkshire Hathaway", "Oaktree"...
    titulo TEXT NOT NULL,
    resumo TEXT NOT NULL DEFAULT '',
    url TEXT,
    tickers TEXT NOT NULL DEFAULT '[]', -- JSON, tickers B3 quando houver
    data_evento TEXT NOT NULL,         -- data do fato em si (AAAA-MM-DD), não da coleta
    coletado_em TEXT NOT NULL,
    forca REAL NOT NULL DEFAULT 0.5,   -- 0..1, força do sinal bruto (tamanho da posição, raridade...)
    payload TEXT NOT NULL DEFAULT '{}',
    estado TEXT NOT NULL DEFAULT 'novo' CHECK (estado IN ('novo','guardado','descartado','promovido')),
    tese_id INTEGER,                   -- evento 'tese' na memória, quando promovida
    triado_em TEXT,
    nota TEXT
);
CREATE INDEX IF NOT EXISTS itens_data ON itens(data_evento);
CREATE INDEX IF NOT EXISTS itens_estado ON itens(estado);

-- Cada gesto do usuário (pontua no jogo). Só acréscimo por convenção.
CREATE TABLE IF NOT EXISTS acoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    item_id INTEGER REFERENCES itens(id),
    acao TEXT NOT NULL,                -- descartar | guardar | promover | vincular
    nota TEXT
);

-- Retratos de carteiras (CDA e 13F) para comparar um período com o anterior.
CREATE TABLE IF NOT EXISTS carteiras (
    fonte TEXT NOT NULL,               -- "cda:Dynamo", "13f:0001067983"
    periodo TEXT NOT NULL,             -- AAAA-MM (CDA) ou AAAA-MM-DD (13F, data do trimestre)
    ativo TEXT NOT NULL,               -- ticker (CDA) ou CUSIP (13F)
    nome TEXT,
    quantidade REAL,
    valor REAL,
    peso REAL,                         -- fração da carteira de ações
    PRIMARY KEY (fonte, periodo, ativo)
);

CREATE TABLE IF NOT EXISTS coletas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    fonte TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ok', 'erro', 'vazio')),
    detalhe TEXT
);
"""


def caminho() -> Path:
    d = config.home() / "radar"
    d.mkdir(parents=True, exist_ok=True)
    return d / "radar.sqlite"


def abrir(path: Path | None = None) -> sqlite3.Connection:
    c = sqlite3.connect(str(path or caminho()), timeout=30)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


def agora() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class Item:
    chave: str
    tipo: str
    fonte: str
    titulo: str
    data_evento: date | str
    resumo: str = ""
    url: str | None = None
    tickers: list[str] = field(default_factory=list)
    forca: float = 0.5
    payload: dict[str, Any] = field(default_factory=dict)


def gravar(c: sqlite3.Connection, itens: list[Item]) -> int:
    """Insere itens novos; ignora os que já existem (pela chave). Devolve quantos entraram."""
    n = 0
    for it in itens:
        if it.tipo not in TIPOS:
            raise ValueError(f"tipo desconhecido: {it.tipo}")
        d = it.data_evento.isoformat() if isinstance(it.data_evento, date) else str(it.data_evento)[:10]
        cur = c.execute(
            "INSERT OR IGNORE INTO itens (chave, tipo, fonte, titulo, resumo, url, tickers, data_evento,"
            " coletado_em, forca, payload) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                it.chave, it.tipo, it.fonte, it.titulo[:300], it.resumo[:2000], it.url,
                json.dumps(sorted(set(it.tickers))), d, agora(), max(0.0, min(1.0, float(it.forca))),
                json.dumps(it.payload, ensure_ascii=False, default=str),
            ),
        )
        n += cur.rowcount
    c.commit()
    return n


def registrar_coleta(c: sqlite3.Connection, fonte: str, status: str, detalhe: Any = "") -> None:
    if not isinstance(detalhe, str):
        detalhe = json.dumps(detalhe, ensure_ascii=False, default=str)
    if len(detalhe) > 20000:  # nunca cortar JSON no meio: guarda um aviso válido
        detalhe = json.dumps({"truncado": True, "inicio": detalhe[:19000]}, ensure_ascii=False)
    c.execute("INSERT INTO coletas (ts, fonte, status, detalhe) VALUES (?,?,?,?)", (agora(), fonte, status, detalhe))
    c.commit()


def linha(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["tickers"] = json.loads(d.get("tickers") or "[]")
    d["payload"] = json.loads(d.get("payload") or "{}")
    return d


def triar(c: sqlite3.Connection, item_id: int, acao: str, nota: str = "", tese_id: int | None = None) -> dict:
    estado = {"descartar": "descartado", "guardar": "guardado", "promover": "promovido", "vincular": None}
    if acao not in estado:
        raise ValueError(f"ação inválida: {acao}")
    if not c.execute("SELECT 1 FROM itens WHERE id=?", (item_id,)).fetchone():
        raise ValueError(f"ideia {item_id} não existe")
    ts = agora()
    if estado[acao]:
        c.execute("UPDATE itens SET estado=?, triado_em=?, nota=COALESCE(NULLIF(?,''), nota) WHERE id=?", (estado[acao], ts, nota, item_id))
    if tese_id is not None:
        c.execute("UPDATE itens SET tese_id=? WHERE id=?", (tese_id, item_id))
    c.execute("INSERT INTO acoes (ts, item_id, acao, nota) VALUES (?,?,?,?)", (ts, item_id, acao, nota or None))
    c.commit()
    return linha(c.execute("SELECT * FROM itens WHERE id=?", (item_id,)).fetchone())


# ---------- texto ----------

TICKER_RE = re.compile(r"\b([A-Z]{4}(?:3|4|5|6|11))\b")


def sem_acento(s: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch)).upper()


_APELIDOS: dict[str, str] = {}
_APELIDO_RE: re.Pattern | None = None
# nomes de pregão que também são palavras comuns em manchete
NOMES_AMBIGUOS = {"VALE", "BRASIL", "ENERGIA", "BANCO", "SANTOS", "OI", "TIM", "VIVO", "GOL", "AZUL", "CIELO", "MOVIDA",
                  "ALPARGATAS", "NATURA", "HAPVIDA", "MELIUZ", "DIRECIONAL", "ALIANSCE", "MARCOPOLO", "TUPY", "TRES TENTOS"}


def definir_apelidos(mapa: dict[str, str]) -> None:
    """Nome de pregão -> ticker (o mais líquido), para achar a empresa em manchete que não cita o código."""
    global _APELIDOS, _APELIDO_RE
    _APELIDOS = {sem_acento(k).strip(): v for k, v in mapa.items() if len(k.strip()) >= 4}
    nomes = sorted(_APELIDOS, key=len, reverse=True)
    _APELIDO_RE = re.compile(r"(?<![A-Z0-9])(" + "|".join(re.escape(n) for n in nomes) + r")(?![A-Z0-9])") if nomes else None


def achar_tickers(texto: str, validos: set[str] | None) -> list[str]:
    """Tickers B3 citados no texto, pelo código ou pelo nome de pregão. Com `validos`, só os que existem no mercado.sqlite."""
    achados = set(TICKER_RE.findall(texto or ""))
    if _APELIDO_RE is not None and texto:
        achados |= {_APELIDOS[n] for n in _APELIDO_RE.findall(sem_acento(texto))}
    if validos is not None:
        achados &= validos
    return sorted(achados)
