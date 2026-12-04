"""Intérprete: pergunta em linguagem natural → `Consulta` com filtros determinísticos explícitos.

O vocabulário (`vocabulario.toml`) é a única fonte de significado. A pergunta é normalizada (minúsculas, sem
acento) e as expressões conhecidas são casadas da mais longa para a mais curta. O que sobra vira texto livre
para o FTS ou fica em `nao_entendido`. Julgamento de preço ("barata") nunca vira filtro.
"""

import json
import re
import tomllib
import unicodedata
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..teses.modelo import METRICAS as METRICAS_TESES
from .modelo import Consulta, Filtro, Relacao

VOCABULARIO = Path(__file__).with_name("vocabulario.toml")

METRICAS_TERMINAL = {
    "calculo:divida_liquida_ebitda": "dívida líquida / EBITDA (12 meses; fatos CVM/SEC)",
    "calculo:margem_ebit": "margem EBIT 12 meses (fatos CVM/SEC)",
    "universo:receita": "receita do último exercício anual (moeda local)",
    "universo:liquidez_brl": "liquidez diária média de 60 pregões (R$)",
}
METRICAS = {**METRICAS_TESES, **METRICAS_TERMINAL}


class _Setor(BaseModel):
    model_config = ConfigDict(extra="forbid")
    termos: list[str] = Field(min_length=1)
    cvm: list[str] = []
    mercado: list[str] = []
    sic: list[str] = []


class _Atalho(BaseModel):
    model_config = ConfigDict(extra="forbid")
    metrica: str
    operador: str
    limiar: float


class _Julgamentos(BaseModel):
    termos: list[str]
    nota: str


class Vocabulario(BaseModel):
    model_config = ConfigDict(extra="forbid")
    versao: str
    setores: dict[str, _Setor]
    temas: dict[str, list[str]] = {}
    produtos: dict[str, list[str]] = {}
    relacoes: dict[str, list[str]]
    filtros: dict[str, _Atalho] = {}
    metricas: dict[str, list[str]] = {}
    operadores: dict[str, list[str]]
    paises: dict[str, list[str]]
    julgamentos: _Julgamentos
    pontos: dict[str, int]
    porte: dict[str, dict[str, float]] = {}
    parada: dict[str, list[str]] = {}

    def model_post_init(self, _):
        for nome, a in self.filtros.items():
            if a.metrica not in METRICAS or a.operador not in {"<", "<=", ">", ">="}:
                raise ValueError(f"atalho {nome!r}: métrica ou operador desconhecido")
        for m in self.metricas:
            if m not in METRICAS:
                raise ValueError(f"métrica desconhecida no vocabulário: {m}")
        for p in self.paises:
            if p not in {"BR", "US"}:
                raise ValueError(f"país desconhecido: {p}")


def normalizar(s: str) -> str:
    s = "".join(ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch)).lower()
    return re.sub(r"\s+", " ", s).strip()


@lru_cache(maxsize=4)
def _ler(caminho: str, mtime: float) -> Vocabulario:
    try:
        dado = tomllib.loads(Path(caminho).read_text())
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"vocabulário inválido ({caminho}): {exc}") from exc
    try:
        return Vocabulario.model_validate(dado)
    except ValidationError as exc:
        raise ValueError(f"vocabulário inválido ({caminho}): {exc.errors()[0]['loc']} {exc.errors()[0]['msg']}") from exc


def carregar_vocabulario(caminho: Path | None = None) -> Vocabulario:
    p = Path(caminho or VOCABULARIO)
    return _ler(str(p), p.stat().st_mtime)


class _Texto:
    """Pergunta normalizada com máscara do que já foi consumido."""

    def __init__(self, pergunta: str):
        self.s = normalizar(pergunta)
        self.usado = [False] * len(self.s)

    def achar(self, termo: str, inicio: int = 0):
        t = normalizar(termo)
        borda_e = r"(?<![\w])" if t[:1].isalnum() else ""
        borda_d = r"(?![\w])" if t[-1:].isalnum() else ""
        for m in re.finditer(borda_e + re.escape(t) + borda_d, self.s[inicio:]):
            a, b = m.start() + inicio, m.end() + inicio
            if not any(self.usado[a:b]):
                return a, b
        return None

    def consumir(self, a: int, b: int):
        for i in range(a, b):
            self.usado[i] = True

    def resto(self) -> list[str]:
        livre = "".join(ch if not u else " " for ch, u in zip(self.s, self.usado))
        return re.findall(r"[\w./-]+", livre)


def _por_tamanho(mapa: dict[str, list[str]]):
    pares = [(t, chave) for chave, termos in mapa.items() for t in termos]
    return sorted(pares, key=lambda p: (-len(normalizar(p[0])), p[0]))


_NUM = r"(-?\d+(?:[.,]\d+)?)\s*(%|x|vezes|bi|bilhoes|bilhao|mi|milhoes|milhao|mil)?"
_ESCALA = {"bi": 1e9, "bilhoes": 1e9, "bilhao": 1e9, "mi": 1e6, "milhoes": 1e6, "milhao": 1e6, "mil": 1e3}


def _filtros_numericos(t: _Texto, vocab: Vocabulario) -> list[Filtro]:
    ops = _por_tamanho(vocab.operadores)
    filtros = []
    for termo, metrica in _por_tamanho(vocab.metricas):
        inicio = 0
        while (pos := t.achar(termo, inicio)) is not None:
            a, b = pos
            depois = t.s[b:b + 40]
            achou = None
            for op_termo, op in ops:
                m = re.match(r"\s*(?:de\s+|e\s+)?" + re.escape(normalizar(op_termo)) + r"\s*" + _NUM, depois)
                if m:
                    achou = (op, m)
                    break
            if not achou:
                inicio = max(b, inicio + 1)
                continue
            op, m = achou
            fim = b + m.end()
            if any(t.usado[a:fim]):
                inicio = max(b, inicio + 1)
                continue
            valor = float(m.group(1).replace(",", "."))
            unidade = m.group(2)
            if unidade == "%":
                valor /= 100
            elif unidade in _ESCALA:
                valor *= _ESCALA[unidade]
            filtros.append(Filtro(metrica=metrica, operador=op, limiar=valor, origem_termo=t.s[a:fim].strip()))
            t.consumir(a, fim)
            inicio = fim
    return filtros


def _resolver_alvo(c, termo: str) -> str | None:
    """Nó do grafo por ticker, nome ou apelido (sem acento, sem caixa)."""
    if c is None or not termo:
        return None
    alvo = normalizar(termo)
    for r in c.execute("SELECT id, nome, tickers FROM nos WHERE tipo IN ('empresa', 'produto', 'insumo') ORDER BY id"):
        nomes = [r["nome"], *json.loads(r["tickers"])]
        nomes += [x["apelido"] for x in c.execute("SELECT apelido FROM nos_apelidos WHERE no=?", (r["id"],))]
        if any(normalizar(n) == alvo or normalizar(n).startswith(alvo + " ") for n in nomes if n):
            return r["id"]
    try:
        r = c.execute("SELECT id FROM universo WHERE lower(ticker)=? OR lower(nome)=? ORDER BY id LIMIT 1",
                      (alvo, alvo)).fetchone()
    except Exception:  # noqa: BLE001
        r = None
    if r:
        no = f"empresa:{r['id']}"
        existe = c.execute("SELECT 1 FROM nos WHERE id=?", (no,)).fetchone()
        return no if existe else None
    return None


_FIM_ALVO = re.compile(r"\s(?:para|no|na|nos|nas|em|com|listad\w*|que|e|do|da|dos|das|de)\s|[,;?]|$")


def interpretar(pergunta: str, c=None, vocab: Vocabulario | None = None) -> Consulta:
    vocab = vocab or carregar_vocabulario()
    t = _Texto(pergunta)
    nao_entendido, notas = [], []

    for termo in sorted(vocab.julgamentos.termos, key=len, reverse=True):
        while (pos := t.achar(termo)) is not None:
            nao_entendido.append(t.s[pos[0]:pos[1]])
            t.consumir(*pos)
            if vocab.julgamentos.nota not in notas:
                notas.append(vocab.julgamentos.nota)

    filtros = _filtros_numericos(t, vocab)
    for termo, nome in sorted(vocab.filtros.items(), key=lambda p: -len(p[0])):
        if (pos := t.achar(termo)) is not None:
            filtros.append(Filtro(metrica=nome.metrica, operador=nome.operador, limiar=nome.limiar,
                                  origem_termo=t.s[pos[0]:pos[1]]))
            t.consumir(*pos)
    for f in filtros:
        if f.metrica.startswith("universo:liquidez") or f.metrica.startswith(("fundamentos:", "triagem:", "tecnico:")):
            notas.append(f"filtro {f.metrica} só existe para ações da B3 (Fundamentus/COTAHIST/triagem)")

    relacoes, produtos = [], []
    for termo, tipo in _por_tamanho(vocab.relacoes):
        while (pos := t.achar(termo)) is not None:
            a, b = pos
            m = _FIM_ALVO.search(t.s, b + 1)
            fim = m.start() if m else len(t.s)
            alvo_txt = t.s[b:fim].strip()
            t.consumir(a, b)
            produto = next((p for termo_p, p in _por_tamanho(vocab.produtos) if normalizar(termo_p) == alvo_txt), None)
            no = _resolver_alvo(c, alvo_txt)
            if no:
                relacoes.append(Relacao(tipo=tipo, alvo=no, origem_termo=t.s[a:fim]))
                t.consumir(b, fim)
            elif produto:
                produtos.append(produto)
                relacoes.append(Relacao(tipo=tipo, alvo=f"produto:{produto}", origem_termo=t.s[a:fim]))
                t.consumir(b, fim)
            elif alvo_txt:
                nao_entendido.append(t.s[a:fim])
                notas.append(f"alvo {alvo_txt!r} não está no grafo; registre a cadeia na entrega 1 antes")
                t.consumir(b, fim)

    temas = []
    for termo, tema in _por_tamanho(vocab.temas):
        if (pos := t.achar(termo)) is not None:
            t.consumir(*pos)
            if tema not in temas:
                temas.append(tema)

    paises = []
    for termo, pais in _por_tamanho(vocab.paises):
        if (pos := t.achar(termo)) is not None:
            t.consumir(*pos)
            if pais not in paises:
                paises.append(pais)

    setores = []
    for termo, setor in _por_tamanho({k: v.termos for k, v in vocab.setores.items()}):
        if (pos := t.achar(termo)) is not None:
            t.consumir(*pos)
            if setor not in setores:
                setores.append(setor)

    for termo, produto in _por_tamanho(vocab.produtos):
        if (pos := t.achar(termo)) is not None:
            t.consumir(*pos)
            if produto not in produtos:
                produtos.append(produto)
    # Produto implica o setor que o fabrica quando o setor do vocabulário já lista o termo.
    for produto in produtos:
        for nome, s in vocab.setores.items():
            if normalizar(produto) in map(normalizar, s.termos) and nome not in setores:
                setores.append(nome)

    parada = set(map(normalizar, vocab.parada.get("termos", [])))
    texto_livre = []
    for palavra in t.resto():
        if palavra in parada or re.fullmatch(r"[\d.,/-]+", palavra):
            continue
        if len(palavra) >= 4:
            texto_livre.append(palavra)
        else:
            nao_entendido.append(palavra)

    return Consulta(
        pergunta=pergunta.strip(), paises=sorted(paises) or ["BR", "US"], setores=setores, temas=temas,
        produtos=produtos, relacoes=relacoes, filtros=filtros, texto_livre=texto_livre,
        nao_entendido=nao_entendido, notas=list(dict.fromkeys(notas)), vocabulario=vocab.versao,
    )


def restringir(consulta: Consulta, universo: str) -> Consulta:
    """Aplica o parâmetro `universo` (br, eua, br_eua) sobre os países lidos da pergunta."""
    permitido = {"br": {"BR"}, "eua": {"US"}, "br_eua": {"BR", "US"}}[universo]
    paises = [p for p in consulta.paises if p in permitido] or sorted(permitido)
    return consulta.model_copy(update={"paises": paises})


ESQUEMA_CONSULTA = {
    "type": "object", "additionalProperties": False,
    "required": ["paises", "setores", "temas", "filtros"],
    "properties": {
        "paises": {"type": "array", "items": {"enum": ["BR", "US"]}},
        "setores": {"type": "array", "items": {"type": "string"}},
        "temas": {"type": "array", "items": {"type": "string"}},
        "produtos": {"type": "array", "items": {"type": "string"}},
        "filtros": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                               "required": ["metrica", "operador", "limiar", "origem_termo"],
                                               "properties": {"metrica": {"type": "string"},
                                                              "operador": {"enum": ["<", "<=", ">", ">="]},
                                                              "limiar": {"type": "number"},
                                                              "origem_termo": {"type": "string"}}}},
        "texto_livre": {"type": "array", "items": {"type": "string"}},
    },
}


def interpretar_llm(pergunta: str, c, conta, investigacao=None, exe=None, vocab=None) -> Consulta | None:
    """Tradução opcional por modelo para o mesmo esquema fechado. Saída inválida → None (chamada valida=0)."""
    from . import modelos

    vocab = vocab or carregar_vocabulario()
    prompt = (
        f"{modelos.DIRETIVA}\n\nTraduza a pergunta para o esquema JSON. Use só estes valores:\n"
        f"setores: {sorted(vocab.setores)}\ntemas: {sorted(vocab.temas)}\nprodutos: {sorted(vocab.produtos)}\n"
        f"métricas: {sorted(METRICAS)}\nNão invente filtro de preço.\n\n"
        f"{modelos.embrulhar(pergunta, modelos.sha(pergunta), 'pergunta')}"
    )
    resposta, registro = modelos.chamar(c, investigacao, "interprete", prompt, ESQUEMA_CONSULTA, conta, exe)
    if not registro:
        return None
    consulta = None
    if resposta is not None:
        try:
            ok = (set(resposta.get("setores", [])) <= set(vocab.setores)
                  and set(resposta.get("temas", [])) <= set(vocab.temas)
                  and set(resposta.get("produtos", [])) <= set(vocab.produtos)
                  and all(f.get("metrica") in METRICAS for f in resposta.get("filtros", [])))
            if ok:
                consulta = Consulta.model_validate(
                    {"pergunta": pergunta, "interprete": "llm", "vocabulario": vocab.versao} | resposta)
        except (ValidationError, AttributeError, TypeError):
            consulta = None
    modelos.gravar_chamada(c, registro, consulta is not None)
    return consulta
