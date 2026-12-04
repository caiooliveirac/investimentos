"""Motor da cascata: decide o destino do próximo real disponível.

Ordem fixa (ver SPEC.md, seção 'Cascata'):
  0. Dados velhos -> alerta, nenhuma alocação.
  1. Rotativo e cheque especial -> quitar primeiro.
  1b. Reserva inicial (starter_reserve_months) -> um colchão mínimo antes de amortizar o resto.
  1c. Demais dívidas caras (CET anual > Selic líquida + margem) -> avalanche.
  2. Reserva de emergência abaixo do alvo -> completar.
  3a. Satélite -> parte limitada do aporte para a melhor tese apta (política de renda variável).
  3b. Núcleo -> aporte vai para as classes mais abaixo do peso-alvo (rebalanceamento por aporte).
  4. Sobra abaixo do aporte mínimo -> aguardar.

O motor é puro e determinístico: mesma entrada, mesma saída.
"""

from __future__ import annotations

import hashlib
import json
from decimal import ROUND_DOWN, Decimal

from .models import ALWAYS_FIRST, Allocation, Debt, FinancialState, Policy, Proposal

CENT = Decimal("0.01")


def _cents(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_DOWN)


def inputs_hash(state: FinancialState, policy: Policy) -> str:
    payload = json.dumps(
        {"state": state.model_dump(mode="json"), "policy": policy.model_dump(mode="json")},
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def safe_net_annual(state: FinancialState, policy: Policy) -> Decimal:
    """Retorno anual líquido do ativo seguro de referência (Tesouro Selic)."""
    return state.macro.selic_annual * (1 - policy.safe_asset_ir_rate)


def expensive_debts(state: FinancialState, policy: Policy) -> list[Debt]:
    hurdle = safe_net_annual(state, policy) + policy.debt_margin
    eligible = [
        d
        for d in state.debts
        if d.balance > 0 and d.prepayable and (d.kind in ALWAYS_FIRST or d.annual_rate > hurdle)
    ]
    # Avalanche: maior custo primeiro; empates resolvidos pelo nome para ser determinístico.
    return sorted(eligible, key=lambda d: (-d.annual_rate, d.name))


def _amortizar(dividas: list[Debt], cash: Decimal, hurdle: Decimal, proposal: Proposal) -> Decimal:
    for debt in dividas:
        if cash <= 0:
            break
        amount = min(cash, _cents(debt.balance))
        why = (
            "Rotativo e cheque especial sempre têm prioridade."
            if debt.kind in ALWAYS_FIRST
            else f"CET de {debt.annual_rate:.1%} a.a. supera o Tesouro Selic líquido de {hurdle:.1%} a.a.; "
            "amortizar é retorno garantido."
        )
        proposal.allocations.append(
            Allocation(destination=f"amortizar: {debt.name}", amount=amount, rule="1-divida-cara", rationale=why)
        )
        cash -= amount
    return cash


def propose(state: FinancialState, policy: Policy) -> Proposal:
    proposal = Proposal(
        status="ok",
        as_of=state.as_of,
        policy_version=policy.version,
        inputs_hash=inputs_hash(state, policy),
    )

    age = (state.as_of - state.macro.reference_date).days
    if age > policy.max_data_age_days:
        proposal.status = "alerta"
        proposal.alerts.append(
            f"Dados macro com {age} dias (limite {policy.max_data_age_days}). "
            "Atualize antes de decidir; nenhuma alocação proposta."
        )
        return proposal

    cash = _cents(state.available_cash)
    hurdle = safe_net_annual(state, policy)

    # 1. Dívidas caras: rotativo/cheque primeiro, depois reserva inicial, depois o resto (avalanche).
    caras = expensive_debts(state, policy)
    urgentes = [d for d in caras if d.kind in ALWAYS_FIRST]
    cash = _amortizar(urgentes, cash, hurdle, proposal)
    resto = [d for d in caras if d.kind not in ALWAYS_FIRST]
    reserva = state.reserve_balance
    inicial = _cents(policy.starter_reserve_months * state.monthly_essential_expenses)
    if resto and cash > 0 and reserva < inicial:
        amount = min(cash, inicial - reserva)
        proposal.allocations.append(
            Allocation(
                destination="reserva de emergência (Tesouro Selic ou CDB liquidez diária >= 100% CDI)",
                amount=amount,
                rule="1b-reserva-inicial",
                rationale=f"Antes de amortizar, um colchão de {policy.starter_reserve_months} mês(es) de despesas "
                f"(R$ {inicial:,.2f}): sem ele, o próximo imprevisto vira rotativo.",
            )
        )
        cash -= amount
        reserva += amount
    cash = _amortizar(resto, cash, hurdle, proposal)

    cheap = [d for d in state.debts if d.balance > 0 and d not in expensive_debts(state, policy)]
    for d in cheap:
        proposal.notes.append(
            f"Dívida '{d.name}' ({d.annual_rate:.1%} a.a.) custa menos que o Tesouro Selic líquido "
            f"({hurdle:.1%} a.a.); manter as parcelas em dia, sem amortização extra."
        )

    # 2. Reserva de emergência
    target = _cents(policy.reserve_target_months * state.monthly_essential_expenses)
    shortfall = max(Decimal(0), target - reserva)
    if cash > 0 and shortfall > 0:
        amount = min(cash, _cents(shortfall))
        proposal.allocations.append(
            Allocation(
                destination="reserva de emergência (Tesouro Selic ou CDB liquidez diária >= 100% CDI)",
                amount=amount,
                rule="2-reserva",
                rationale=f"Reserva em R$ {reserva:,.2f}, alvo R$ {target:,.2f} "
                f"({policy.reserve_target_months} meses de despesas essenciais).",
            )
        )
        cash -= amount

    # 3a. Satélite: só com tese apta e dentro dos limites da política de renda variável
    if cash >= policy.min_ticket and state.satelite and state.satelite.candidatos:
        cash -= _satellite_allocations(cash, state, policy, proposal)

    # 3b. Núcleo
    if cash >= policy.min_ticket and policy.core:
        proposal.allocations.extend(_core_allocations(cash, policy))
        cash = Decimal(0)

    # 4. Aguardar
    if cash > 0:
        reason = (
            f"sobra de R$ {cash:,.2f} abaixo do aporte mínimo de R$ {policy.min_ticket:,.2f}"
            if cash < policy.min_ticket
            else "nenhuma classe de núcleo configurada"
        )
        proposal.allocations.append(
            Allocation(
                destination="aguardar no Tesouro Selic / conta remunerada",
                amount=cash,
                rule="4-aguardar",
                rationale=f"Nada a investir agora: {reason}.",
            )
        )

    if not proposal.allocations:
        proposal.notes.append("Nenhum dinheiro novo disponível. Nada a fazer hoje.")
    return proposal


def _satellite_allocations(cash: Decimal, state: FinancialState, policy: Policy, proposal: Proposal) -> Decimal:
    from .rv.politica import Candidato, espaco_satelite

    sat = state.satelite
    investido = float(sum((c.current_value for c in policy.core), Decimal(0))) + sat.valor_satelite
    cands = [Candidato(**c.model_dump()) for c in sat.candidatos]
    escolhas = espaco_satelite(float(cash), investido, sat.valor_satelite, cands, sat.valor_grupo, policy.renda_variavel)
    usado = Decimal(0)
    for c, valor, why in escolhas:
        amount = _cents(Decimal(str(valor)))
        if amount < policy.min_ticket:
            continue
        proposal.allocations.append(
            Allocation(destination=f"satélite: {c.ticker}", amount=amount, rule="3a-satelite", rationale=why)
        )
        usado += amount
    return usado


def _core_allocations(cash: Decimal, policy: Policy) -> list[Allocation]:
    classes = policy.core
    total_after = sum((c.current_value for c in classes), Decimal(0)) + cash
    deficits = {c.name: max(Decimal(0), c.target_weight * total_after - c.current_value) for c in classes}
    deficit_sum = sum(deficits.values(), Decimal(0))

    raw = {c.name: _cents(cash * deficits[c.name] / deficit_sum) for c in classes} if deficit_sum else {}
    # Fatias abaixo do mínimo vão para a classe com maior déficit (menos boletos, menos custo).
    biggest = max(classes, key=lambda c: (deficits[c.name], c.name)).name
    for name in list(raw):
        if name != biggest and raw[name] < policy.min_ticket:
            raw[biggest] += raw.pop(name)
    raw[biggest] += cash - sum(raw.values(), Decimal(0))  # resíduo de centavos

    out = []
    for c in classes:
        amount = raw.get(c.name, Decimal(0))
        if amount <= 0:
            continue
        current_w = c.current_value / (total_after - cash) if total_after - cash > 0 else Decimal(0)
        out.append(
            Allocation(
                destination=f"núcleo: {c.name} via {c.instrument}",
                amount=amount,
                rule="3-nucleo",
                rationale=f"Peso atual {current_w:.1%} vs alvo {c.target_weight:.1%}; "
                "aporte direcionado à classe abaixo do alvo, sem vender nada.",
            )
        )
    return out
