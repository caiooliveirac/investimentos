"""Formulário "Meus dados": o que só o usuário sabe (caixa do mês, gastos, reserva, dívidas, núcleo).

É a segunda escrita do painel (a primeira é a triagem do radar) e grava um único arquivo:
$INVESTIR_HOME/entrada/estado.json. O ritual lê esse arquivo; um investir-ritual.path roda o
ritual assim que ele muda, para a tela Hoje refletir os números novos em segundos.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from .. import config
from ..models import Debt, DebtKind
from . import dados, paginas
from .paginas import e

TIPOS_DIVIDA = {
    "cartao_rotativo": "Cartão (rotativo)",
    "cheque_especial": "Cheque especial",
    "pessoal": "Empréstimo pessoal",
    "consignado": "Consignado",
    "financiamento": "Financiamento",
    "estudantil": "Estudantil",
    "outra": "Outra",
}
LINHAS_VAZIAS = 2
MAX_DIVIDAS = 12


class Invalido(ValueError):
    pass


def numero(txt: str | None, campo: str, obrigatorio: bool = True) -> Decimal | None:
    """Aceita 1.234,56 · 1234,56 · 1234.56 · R$ 20.000 (vinte mil). Nunca negativo."""
    s = re.sub(r"[R$\s%]", "", txt or "")
    if not s:
        if obrigatorio:
            raise Invalido(f"Preencha {campo}.")
        return None
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", s):  # 20.000 é vinte mil, não vinte
        s = s.replace(".", "")
    try:
        v = Decimal(s)
    except InvalidOperation:
        raise Invalido(f"{campo}: “{txt}” não é um número.") from None
    if v < 0 or not v.is_finite():
        raise Invalido(f"{campo} não pode ser negativo.")
    return v


def atual() -> dict[str, Any]:
    """O que está valendo: o arquivo do painel, o arquivo à mão ou o último retrato do ritual."""
    arq = dados.estado_arquivo()
    if arq:
        return arq
    ev = dados.ultimo("estado")
    return ev["payload"] if ev else {}


def ler_formulario(form, nomes_nucleo: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "available_cash": str(numero(form.get("available_cash"), "o dinheiro novo do mês")),
        "monthly_essential_expenses": str(numero(form.get("monthly_essential_expenses"), "os gastos essenciais")),
        "reserve_balance": str(numero(form.get("reserve_balance"), "a reserva de emergência")),
        "debts": [],
        "nucleo_atual": {},
    }
    for i in range(MAX_DIVIDAS):
        nome = (form.get(f"d{i}_nome") or "").strip()[:80]
        if not nome:
            continue
        tipo = form.get(f"d{i}_tipo") or "outra"
        if tipo not in TIPOS_DIVIDA:
            raise Invalido(f"{nome}: tipo de dívida desconhecido.")
        taxa = numero(form.get(f"d{i}_taxa"), f"a taxa de {nome}")
        d = Debt(name=nome, kind=DebtKind(tipo), balance=numero(form.get(f"d{i}_saldo"), f"o saldo de {nome}"),
                 monthly_rate=taxa / 100, prepayable=form.get(f"d{i}_quita") == "1")
        out["debts"].append(d.model_dump(mode="json"))
    for i, n in enumerate(nomes_nucleo):
        v = numero(form.get(f"n{i}"), n, obrigatorio=False)
        if v is not None:
            out["nucleo_atual"][n] = str(v)
    out["atualizado_em"] = datetime.now(UTC).isoformat()
    return out


def gravar(conteudo: dict[str, Any]) -> None:
    d = config.entrada_dir()
    d.mkdir(exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".estado-", suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(conteudo, f, ensure_ascii=False, indent=2)
    os.replace(tmp, d / "estado.json")


# ---------- página ----------

def _v(x: Any) -> str:
    """Decimal em texto para o campo, no formato brasileiro e sem zeros à toa."""
    if x in (None, ""):
        return ""
    v = Decimal(str(x))
    s = f"{v:,.2f}".replace(",", "§").replace(".", ",").replace("§", ".")
    return s[:-3] if s.endswith(",00") else s


def _pct(x: Any) -> str:
    """Fração em % sem zeros à direita: 0.018 vira 1,8."""
    if x in (None, ""):
        return ""
    v = (Decimal(str(x)) * 100).normalize()
    return f"{v:f}".replace(".", ",")


def _campo(nome: str, rotulo: str, valor: str, ajuda: str = "") -> str:
    return f"""<label class="campo"><span>{rotulo}</span>
  <span class="entrada-moeda"><span aria-hidden="true">R$</span><input name="{nome}" value="{e(valor)}" inputmode="decimal" autocomplete="off" required></span>
  {f'<small>{ajuda}</small>' if ajuda else ''}</label>"""


def pagina(email: str, selo: str, erro: str | None = None) -> str:
    est = atual()
    pol = config.load_policy()
    dividas = list(est.get("debts") or [])
    linhas = []
    for i, d in enumerate(dividas + [{}] * LINHAS_VAZIAS):
        if i >= MAX_DIVIDAS:
            break
        opcoes = "".join(f'<option value="{k}"{" selected" if d.get("kind", "outra") == k else ""}>{n}</option>' for k, n in TIPOS_DIVIDA.items())
        taxa = _pct(d.get("monthly_rate"))
        quita = d.get("prepayable", True)
        linhas.append(f"""<fieldset class="divida">
  <legend class="sr">Dívida {i + 1}</legend>
  <label class="campo nome"><span>Nome</span><input name="d{i}_nome" value="{e(d.get('name', ''))}" placeholder="ex.: financiamento do carro" maxlength="80"></label>
  <label class="campo"><span>Tipo</span><select name="d{i}_tipo">{opcoes}</select></label>
  <label class="campo"><span>Saldo devedor</span><span class="entrada-moeda"><span aria-hidden="true">R$</span><input name="d{i}_saldo" value="{e(_v(d.get('balance')))}" inputmode="decimal"></span></label>
  <label class="campo"><span>Juros (% ao mês, CET)</span><input name="d{i}_taxa" value="{e(taxa)}" inputmode="decimal" placeholder="1,8"></label>
  <label class="marcar"><input type="checkbox" name="d{i}_quita" value="1"{" checked" if quita else ""}> Posso quitar antes</label>
</fieldset>""")
    atual_nucleo = est.get("nucleo_atual") or {c.name: str(c.current_value) for c in pol.core}
    nucleo = "".join(
        f"""<label class="campo"><span>{e(c.name.replace("_", " ").capitalize())} <span class="mudo">({e(c.instrument)})</span></span>
  <span class="entrada-moeda"><span aria-hidden="true">R$</span><input name="n{i}" value="{e(_v(atual_nucleo.get(c.name)))}" inputmode="decimal" placeholder="0"></span></label>"""
        for i, c in enumerate(pol.core))
    quando = est.get("atualizado_em")
    corpo = f"""<section class="cabeca curta">
  <p class="data">Meus dados</p>
  <h1>Os números que só você sabe.</h1>
  <p class="sub">O ritual usa estes valores para decidir o destino do dinheiro do mês. Ficam só no servidor, em um arquivo seu.
  {f'Última atualização {paginas.quando(quando)}.' if quando else ''}</p>
</section>
{f'<p class="erro-form" role="alert">{e(erro)}</p>' if erro else ''}
<form method="post" action="/dados" class="form-dados">
<section class="bloco">
  <header class="bloco-topo"><h2>Este mês</h2></header>
  <div class="campos">
    {_campo("available_cash", "Dinheiro novo para destinar", _v(est.get("available_cash")), "O que sobrou no mês e pode ir para dívida, reserva ou investimento.")}
    {_campo("monthly_essential_expenses", "Gastos essenciais por mês", _v(est.get("monthly_essential_expenses")), "Moradia, comida, saúde, transporte. Define o tamanho da reserva.")}
    {_campo("reserve_balance", "Reserva de emergência hoje", _v(est.get("reserve_balance")), "Só o que está em liquidez diária e baixo risco.")}
  </div>
</section>
<section class="bloco">
  <header class="bloco-topo"><h2>Dívidas</h2><p>Deixe o nome em branco para apagar uma linha. Saldo zero mantém a dívida sem prioridade.</p></header>
  {''.join(linhas)}
</section>
{f'''<section class="bloco">
  <header class="bloco-topo"><h2>Núcleo hoje</h2><p>Quanto você já tem em cada classe. O aporte vai para quem está mais abaixo do alvo.</p></header>
  <div class="campos">{nucleo}</div>
</section>''' if pol.core else ''}
<div class="acoes-form"><button type="submit">Salvar e recalcular</button><a href="/">Cancelar</a></div>
</form>"""
    return paginas._layout("Meus dados", "hoje", email, corpo, selo)


async def tela(request: Request) -> Response:
    return HTMLResponse(pagina(request.state.email, paginas.selo(dados.integridade())))


async def salvar(request: Request) -> Response:
    form = await request.form(max_files=0, max_fields=120)
    pol = config.load_policy()
    try:
        conteudo = ler_formulario(form, [c.name for c in pol.core])
    except (Invalido, ValueError) as ex:
        # Volta com os valores salvos; o "voltar" do navegador recupera o que foi digitado.
        msg = str(ex) if isinstance(ex, Invalido) else "Algum valor não fecha. Confira saldos e taxas."
        return HTMLResponse(pagina(request.state.email, paginas.selo(dados.integridade()), msg), status_code=400)
    gravar(conteudo)
    return RedirectResponse("/?salvo=1", status_code=303)
