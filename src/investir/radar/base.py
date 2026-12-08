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
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from .. import config

TIPOS = {
    "gestora": "Gestora",  # carteira mensal de fundo brasileiro (CVM CDA)
    "guru": "Guru",  # 13F de investidor americano (SEC)
    "fato": "Fato relevante",  # CVM IPE, via mercado.noticias
    "insider": "Administradores",  # negociação de administradores (CVM IPE)
    "carta": "Carta",  # carta de gestora, memo, análise publicada (RSS ou página)
    "lead": "Pista",  # notícia ou entrevista sem transcrição autorizada (nunca vira carta)
    "mercado": "Mercado",  # anomalia de preço/volume no mercado.sqlite
    "discussao": "Discussão",  # Bluesky e YouTube citando o papel
    "manual": "Você",  # tweet, artigo ou dica registrada à mão pelo Claude
    "qualidade": "Qualidade a preço",  # triagem da pesquisa: qualidade, retorno implícito e convicção de gestoras
    "analise": "Casa de análise",  # recomendação, preço-alvo ou carteira de banco/corretora/research
}
ESTADOS = ("novo", "guardado", "descartado", "promovido")

COM_NOVIDADES = "sucesso_com_novidades"
SEM_NOVIDADES = "sucesso_sem_novidades"
PARCIAL = "parcial"
ERRO = "erro"
DESABILITADA = "desabilitada"
SEM_COMPARAVEIS = "sem_comparaveis"
SUCESSOS = (COM_NOVIDADES, SEM_NOVIDADES)
STATUS_COLETA = (*SUCESSOS, PARCIAL, ERRO, DESABILITADA, SEM_COMPARAVEIS)

# Cadências de publicação/coleta, em dias corridos. Mercado tem folga para fins de semana;
# mês/trimestre têm folga para sua duração variável. Não medem o frescor do mercado.sqlite.
CADENCIAS = {"mercado": 1, "feeds": 1, "cda": 31, "13f": 93, "discussoes": 1, "historico": 31, "trechos": 7}
LIMITES_DIAS = CADENCIAS | {"mercado": 3}

# O CHECK original não aceita os novos estados. Mantemos os antigos para leitura de
# históricos e compatibilidade com a triagem da pesquisa (que também usa coletas).
_COLETAS = """
CREATE TABLE IF NOT EXISTS coletas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    fonte TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ok', 'erro', 'vazio',
        'sucesso_com_novidades', 'sucesso_sem_novidades', 'parcial', 'desabilitada', 'sem_comparaveis')),
    detalhe TEXT
)
"""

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

""" + _COLETAS + ";"


def caminho(*, criar: bool = True) -> Path:
    d = config.home(criar=criar) / "radar"
    if criar:
        d.mkdir(parents=True, exist_ok=True)
    return d / "radar.sqlite"


def abrir(path: Path | str | None = None) -> sqlite3.Connection:
    c = sqlite3.connect(str(path or caminho()), timeout=30)
    try:
        c.row_factory = sqlite3.Row
        c.executescript(SCHEMA)
        _migrar_coletas(c)
    except BaseException:
        c.close()
        raise
    return c


def _migrar_coletas(c: sqlite3.Connection) -> None:
    """Amplia o CHECK de uma base antiga, atomicamente; IDs e registros são preservados."""
    def antiga() -> bool:
        return SEM_COMPARAVEIS not in c.execute(
            "SELECT sql FROM sqlite_master WHERE name='coletas' AND type='table'"
        ).fetchone()[0]

    if antiga():
        # Reconfere após obter o lock: outro gravador pode já ter migrado.
        with c:
            c.execute("BEGIN IMMEDIATE")
            if antiga():
                c.execute("ALTER TABLE coletas RENAME TO coletas_antigas")
                c.execute(_COLETAS)
                c.execute("INSERT INTO coletas SELECT * FROM coletas_antigas")
                c.execute("DROP TABLE coletas_antigas")


def abrir_leitura(path: Path | None = None) -> sqlite3.Connection | None:
    """Sem criar banco, inicializar tabelas ou migrar o esquema."""
    p = path or caminho(criar=False)
    if not p.exists():
        return None
    c = sqlite3.connect(f"{p.resolve().as_uri()}?mode=ro", uri=True, timeout=30)
    c.row_factory = sqlite3.Row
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


def gravar(c: sqlite3.Connection, itens: list[Item], *, commit: bool = True) -> int:
    """Insere itens novos; ignora duplicatas. commit=False permite uma coleta atômica maior."""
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
    if commit:
        c.commit()
    return n


def refazer_novos(c: sqlite3.Connection, itens: list[Item], anteriores: list[sqlite3.Row]) -> tuple[int, int]:
    """Reconcilia um recorte recalculado, sem mexer no que já recebeu triagem.

    Mantém ID/data de coleta quando nada mudou, inclusive nas revalidações
    CDA. Protege também itens vinculados a tese ou com gesto registrado em
    `acoes` (ex.: `radar_vincular`, que mantém estado='novo'). O chamador
    delimita o recorte e confirma a transação.
    """
    por_chave = {it.chave: it for it in itens}
    com_acao = {r[0] for r in c.execute("SELECT DISTINCT item_id FROM acoes WHERE item_id IS NOT NULL")}
    refeitos = 0
    for r in anteriores:
        it = por_chave.pop(r["chave"], None)
        if r["estado"] != "novo" or r["triado_em"] is not None or r["tese_id"] is not None or r["id"] in com_acao:
            continue
        if it is None:
            refeitos += c.execute(
                "DELETE FROM itens WHERE id=? AND estado='novo' AND triado_em IS NULL AND tese_id IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM acoes WHERE item_id=itens.id)",
                (r["id"],),
            ).rowcount
            continue
        campos = ("titulo", "resumo", "url", "tickers", "data_evento", "forca", "payload")
        valores = (it.titulo[:300], it.resumo[:2000], it.url, json.dumps(sorted(set(it.tickers))),
                   it.data_evento.isoformat() if isinstance(it.data_evento, date) else str(it.data_evento)[:10],
                   max(0.0, min(1.0, float(it.forca))), json.dumps(it.payload, ensure_ascii=False, default=str))
        if valores != tuple(r[k] for k in campos):
            refeitos += c.execute(
                "UPDATE itens SET " + ",".join(f"{k}=?" for k in campos) +
                ", coletado_em=? WHERE id=? AND estado='novo' AND triado_em IS NULL AND tese_id IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM acoes WHERE item_id=itens.id)",
                (*valores, agora(), r["id"]),
            ).rowcount
    return gravar(c, list(por_chave.values()), commit=False), refeitos


def registrar_coleta(c: sqlite3.Connection, fonte: str, status: str, detalhe: Any = "",
                     *, ts: str | None = None) -> None:
    # O resumo seguro do coletor precisa continuar legível mesmo se o detalhe
    # completo (contagens por subfonte, fundos etc.) superar o limite.
    resumo = detalhe if isinstance(detalhe, dict) and detalhe.get("versao_status") == 1 else None
    if not isinstance(detalhe, str):
        detalhe = json.dumps(detalhe, ensure_ascii=False, default=str)
    if len(detalhe) > 20000:  # nunca cortar JSON no meio: guarda um aviso válido
        reduzido = {"truncado": True, "inicio": detalhe[:19000]}
        if resumo is not None:
            reduzido = {"truncado": True, "versao_status": 1, "detalhe": resumo.get("detalhe", "")[:2000],
                        "sem_consulta": resumo.get("sem_consulta", False), "novos": resumo.get("novos", 0),
                        "comparacao_validada": resumo.get("comparacao_validada", False)}
        detalhe = json.dumps(reduzido, ensure_ascii=False)
    c.execute("INSERT INTO coletas (ts, fonte, status, detalhe) VALUES (?,?,?,?)", (ts or agora(), fonte, status, detalhe))
    c.commit()


def grupo_fonte(fonte: str) -> str | None:
    if fonte in CADENCIAS:
        return fonte
    if fonte.startswith("feed:"):
        return "feeds"
    if fonte.startswith("13f:"):
        return "13f"
    if fonte in ("bluesky", "x", "google_noticias") or fonte.startswith(("youtube:", "bluesky:")):
        return "discussoes"
    return None  # triagem da pesquisa não é uma coleta do Radar


def _resultado_registrado(r: sqlite3.Row) -> tuple[str, str, bool]:
    """Não publica detalhes livres do coletor antigo (exceções/URLs podiam conter segredos)."""
    try:
        det = json.loads(r["detalhe"] or "{}")
    except ValueError:
        det = {}
    det = det if isinstance(det, dict) else {}
    status, fonte = r["status"], r["fonte"]
    # Antes da comparação explícita, 13F "sem novidades" também podia significar
    # menos de dois relatórios. Não atribui sucesso a esse registro ambíguo.
    if grupo_fonte(fonte) == "13f" and status == SEM_NOVIDADES and det.get("comparacao_validada") is not True:
        return "legado", "Registro antigo sem prova de dois relatórios comparáveis.", False
    if status in STATUS_COLETA:
        if det.get("versao_status") == 1:
            detalhe = det.get("detalhe", "") if isinstance(det.get("detalhe"), str) else ""
            return status, detalhe, status in SUCESSOS and not det.get("sem_consulta")
        return status, "Falha registrada anteriormente." if status == ERRO else "", status in SUCESSOS
    if fonte == "13f" and status == "vazio" and "INVESTIR_SEC_UA" in (r["detalhe"] or ""):
        return DESABILITADA, "Falta configurar INVESTIR_SEC_UA.", False
    # Só reaproveita sucessos antigos inequívocos. 'vazio' também significava
    # falta de configuração/dados; 'ok' podia esconder falhas em discussões/histórico.
    n = det.get("novos")
    if grupo_fonte(fonte) == "13f" and n == 0:
        return "legado", "Registro antigo sem prova de dois relatórios comparáveis.", False
    if isinstance(n, int) and (
        fonte.startswith(("feed:", "13f:", "youtube:", "bluesky:"))
        or (fonte in ("bluesky", "x", "google_noticias") and det.get("erros") == [])
        or (fonte == "cda" and isinstance(det.get("meses"), list) and len(det["meses"]) >= 2 and det.get("fundos"))
    ):
        return (COM_NOVIDADES if n else SEM_NOVIDADES), "", True
    if fonte in ("bluesky", "x", "google_noticias") and status == "ok" and det.get("erros"):
        return PARCIAL, "Houve falhas em consultas anteriores.", False
    return "legado", "Registro antigo sem confirmação de sucesso.", False


def saude_fontes(path: Path | None = None, *, agora_em: datetime | None = None) -> dict[str, Any]:
    """Contrato de leitura para Radar/saúde operacional; sem HTML, rede ou criação de base.

    Retorna status da base (ok/base_ausente/erro) e fontes (grupos e subfontes registradas),
    com datas ISO UTC, cadência, limite de idade e indicador de dado antigo. Parcial
    nunca renova o último sucesso completo. Uma tentativa frustrada também sinaliza
    como antigo o último dado válido, mesmo dentro da cadência.
    """
    por_fonte: dict[str, dict] = {}
    agora_em = agora_em or datetime.now(UTC)
    status_base = "ok"
    try:
        c = abrir_leitura(path)
        if c is None:
            status_base = "base_ausente"
        else:
            with closing(c):
                for r in c.execute("SELECT fonte, ts, status, detalhe FROM coletas ORDER BY ts, id"):
                    fonte = r["fonte"]
                    if grupo_fonte(fonte) is None:
                        continue
                    status, detalhe, sucesso = _resultado_registrado(r)
                    anterior = por_fonte.get(fonte, {})
                    por_fonte[fonte] = {
                        "status": status, "detalhe": detalhe, "ultima_tentativa": r["ts"],
                        "ultimo_sucesso": r["ts"] if sucesso else anterior.get("ultimo_sucesso"),
                    }
    except (sqlite3.Error, OSError):
        status_base = "erro"
        por_fonte.clear()

    # Grupos sem registro agregado no coletor antigo: sabemos que houve tentativas,
    # mas não há prova de que todas as subfontes foram consultadas com sucesso.
    for grupo in CADENCIAS:
        if grupo not in por_fonte:
            tentativas = [v["ultima_tentativa"] for f, v in por_fonte.items() if grupo_fonte(f) == grupo]
            if tentativas:
                por_fonte[grupo] = {"status": "legado", "detalhe": "Só há registros individuais.",
                                    "ultima_tentativa": max(tentativas), "ultimo_sucesso": None}

    fontes = []
    for fonte in dict.fromkeys([*CADENCIAS, "x", *sorted(por_fonte)]):
        grupo = grupo_fonte(fonte)
        v = por_fonte.get(fonte, {"status": "sem_tentativa", "detalhe": "",
                                 "ultima_tentativa": None, "ultimo_sucesso": None})
        ultimo = v["ultimo_sucesso"]
        antigo = False
        if ultimo:
            try:
                idade = agora_em - datetime.fromisoformat(ultimo)
                antigo = not timedelta(0) <= idade <= timedelta(days=LIMITES_DIAS[grupo]) or v["status"] not in SUCESSOS
            except (ValueError, TypeError):
                antigo = True
        fontes.append({"fonte": fonte, "grupo": grupo, **v,
                       "cadencia_dias": CADENCIAS[grupo], "limite_dias": LIMITES_DIAS[grupo], "antigo": antigo})
    return {"status": status_base, "fontes": fontes}


def _json_tipo(raw: Any, default: Any) -> Any:
    """JSON de coluna do radar. Valor ilegível ou do tipo errado vira o padrão, sem exceção."""
    if raw in (None, ""):
        return default
    try:
        v = json.loads(raw)
    except (TypeError, ValueError):
        return default
    return v if isinstance(v, type(default)) else default


def linha(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["tickers"] = _json_tipo(d.get("tickers"), [])
    d["payload"] = _json_tipo(d.get("payload"), {})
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
