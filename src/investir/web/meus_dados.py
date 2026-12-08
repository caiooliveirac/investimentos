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
from contextlib import closing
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
    """O que está valendo: o arquivo do painel, o arquivo à mão ou o último retrato íntegro do ritual."""
    arq = dados.estado_arquivo()
    if arq:
        return arq
    c = dados.abrir_se_integra()
    if c is None:
        return {}
    with closing(c):
        ev = dados._ultimo(c, "estado")
    return ev["payload"] if ev else {}


def ler_formulario(form, nomes_nucleo: list[str]) -> dict[str, Any]:
    """Aceita dados parciais: com a renda, o resto se deriva; o que faltar fica listado em "faltando".

    gastos do mês = outros gastos + faturas + parcelas das dívidas
    dinheiro novo = renda - gastos do mês (ou o valor digitado, se o usuário souber)
    """
    renda = numero(form.get("renda_mensal"), "a renda do mês", obrigatorio=False)
    faturas = numero(form.get("faturas_cartao"), "as faturas do cartão", obrigatorio=False)
    fixos = numero(form.get("gastos_fixos"), "os outros gastos", obrigatorio=False)
    caixa = numero(form.get("available_cash"), "o dinheiro novo do mês", obrigatorio=False)
    essenciais = numero(form.get("monthly_essential_expenses"), "os gastos essenciais", obrigatorio=False)
    reserva = numero(form.get("reserve_balance"), "a reserva de emergência", obrigatorio=False) or Decimal(0)
    if renda is None and caixa is None:
        raise Invalido("Preencha a renda do mês (ou quanto sobra para destinar).")

    out: dict[str, Any] = {"debts": [], "nucleo_atual": {}}
    parcelas = Decimal(0)
    for i in range(MAX_DIVIDAS):
        nome = (form.get(f"d{i}_nome") or "").strip()[:80]
        if not nome:
            continue
        tipo = form.get(f"d{i}_tipo") or "outra"
        if tipo not in TIPOS_DIVIDA:
            raise Invalido(f"{nome}: tipo de dívida desconhecido.")
        taxa = numero(form.get(f"d{i}_taxa"), f"a taxa de {nome}", obrigatorio=False) or Decimal(0)
        d = Debt(name=nome, kind=DebtKind(tipo), balance=numero(form.get(f"d{i}_saldo"), f"o saldo de {nome}"),
                 monthly_rate=taxa / 100, prepayable=form.get(f"d{i}_quita") == "1")
        dd = d.model_dump(mode="json")
        parcela = numero(form.get(f"d{i}_parcela"), f"a parcela de {nome}", obrigatorio=False)
        if parcela is not None:
            dd["parcela"] = str(parcela)
            parcelas += parcela
        out["debts"].append(dd)

    faltando = []
    if faturas is None:
        faltando.append("faturas do cartão")
    if fixos is None:
        faltando.append("outros gastos do mês")
    if essenciais is None and not faltando:
        essenciais = fixos + faturas + parcelas
    if caixa is None and essenciais is not None:
        caixa = max(Decimal(0), renda - essenciais)
    out.update({
        "available_cash": str(caixa) if caixa is not None else None,
        "monthly_essential_expenses": str(essenciais) if essenciais is not None else None,
        "reserve_balance": str(reserva),
        "renda_mensal": str(renda) if renda is not None else None,
        "faturas_cartao": str(faturas) if faturas is not None else None,
        "gastos_fixos": str(fixos) if fixos is not None else None,
        "faltando": faltando,
    })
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


def _campo(nome: str, rotulo: str, valor: str, ajuda: str = "", obrigatorio: bool = False) -> str:
    return f"""<label class="campo"><span>{rotulo}</span>
  <span class="entrada-moeda"><span aria-hidden="true">R$</span><input name="{nome}" value="{e(valor)}" inputmode="decimal" autocomplete="off"{" required" if obrigatorio else ""}></span>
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
  <label class="campo"><span>Parcela mensal</span><span class="entrada-moeda"><span aria-hidden="true">R$</span><input name="d{i}_parcela" value="{e(_v(d.get('parcela')))}" inputmode="decimal"></span></label>
  <label class="campo"><span>Juros (% ao mês, CET)</span><input name="d{i}_taxa" value="{e(taxa)}" inputmode="decimal" placeholder="0"></label>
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
  <header class="bloco-topo"><h2>Este mês</h2><p>Você pode salvar um rascunho com a renda ou o dinheiro que sobra. Para gerar uma proposta, preencha também as faturas e os outros gastos (digite 0 se não houver).</p></header>
  <div class="campos">
    {_campo("renda_mensal", "Renda líquida do mês", _v(est.get("renda_mensal")), "O que cai na conta, já sem impostos.")}
    {_campo("faturas_cartao", "Faturas de cartão deste mês", _v(est.get("faturas_cartao")), "A soma das faturas de todos os cartões que vencem no mês.")}
    {_campo("gastos_fixos", "Outros gastos do mês", _v(est.get("gastos_fixos")), "O que sai fora do cartão: aluguel, condomínio, escola, contas, Pix. As parcelas das dívidas abaixo já entram sozinhas.")}
    {_campo("reserve_balance", "Reserva de emergência hoje", _v(est.get("reserve_balance")), "Só o que está em liquidez diária e baixo risco. Sem reserva, deixe em branco.")}
  </div>
  <details class="ajuste"><summary>Já sei quanto sobra este mês</summary>
    <div class="campos">{_campo("available_cash", "Dinheiro novo para destinar", "" if est.get("renda_mensal") else _v(est.get("available_cash")), "Se preencher, vale este número em vez de renda menos gastos.")}</div>
  </details>
</section>
<section class="bloco">
  <header class="bloco-topo"><h2>Dívidas</h2><p>Inclua financiamentos e dinheiro emprestado de pessoas (juros 0). Deixe o nome em branco para apagar uma linha.</p></header>
  {''.join(linhas)}
</section>
{f'''<section class="bloco">
  <header class="bloco-topo"><h2>Núcleo hoje</h2><p>Quanto você já tem em cada classe. O aporte vai para quem está mais abaixo do alvo.</p></header>
  <div class="campos">{nucleo}</div>
</section>''' if pol.core else ''}
<div class="acoes-form"><button type="submit">Salvar e recalcular</button><a href="/">Cancelar</a></div>
</form>"""
    return paginas._layout("Meus dados", "dados", email, corpo, selo)


def tela(request: Request) -> Response:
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
