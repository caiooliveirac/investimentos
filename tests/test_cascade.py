from datetime import date
from decimal import Decimal as D

import pytest

from investir.cascade import propose
from investir.models import AssetClass, Debt, DebtKind, FinancialState, MacroSnapshot, Policy

TODAY = date(2026, 12, 3)


def macro(selic="0.15", ref=TODAY):
    return MacroSnapshot(selic_annual=D(selic), reference_date=ref)


def core():
    return [
        AssetClass(name="renda_fixa_ipca", target_weight=D("0.5"), current_value=D(0), instrument="Tesouro IPCA+"),
        AssetClass(name="acoes_brasil", target_weight=D("0.25"), current_value=D(0), instrument="BOVA11"),
        AssetClass(name="acoes_global", target_weight=D("0.25"), current_value=D(0), instrument="IVVB11"),
    ]


def state(cash="500", reserve="0", expenses="1000", debts=(), m=None):
    return FinancialState(
        as_of=TODAY,
        available_cash=D(cash),
        monthly_essential_expenses=D(expenses),
        reserve_balance=D(reserve),
        debts=list(debts),
        macro=m or macro(),
    )


def test_cartao_rotativo_sempre_primeiro_mesmo_com_reserva_vazia():
    debts = [Debt(name="cartão", kind=DebtKind.CARTAO_ROTATIVO, balance=D(300), monthly_rate=D("0.12"))]
    p = propose(state(cash="500", debts=debts), Policy(core=core()))
    assert p.allocations[0].rule == "1-divida-cara"
    assert p.allocations[0].amount == D("300.00")
    assert p.allocations[1].rule == "2-reserva"
    assert p.total_allocated == D("500.00")


def test_avalanche_paga_maior_custo_primeiro():
    debts = [
        Debt(name="pessoal", kind=DebtKind.PESSOAL, balance=D(1000), monthly_rate=D("0.04")),
        Debt(name="consignado", kind=DebtKind.CONSIGNADO, balance=D(1000), monthly_rate=D("0.018")),
    ]
    p = propose(state(cash="1500", reserve="1000", debts=debts), Policy())
    assert [a.destination for a in p.allocations[:2]] == ["amortizar: pessoal", "amortizar: consignado"]
    assert p.allocations[1].amount == D("500.00")


def test_reserva_inicial_antes_de_amortizar_divida_cara_comum():
    # Sem nenhuma reserva: rotativo primeiro, depois 1 mês de despesas, depois o financiamento caro.
    debts = [
        Debt(name="carro", kind=DebtKind.FINANCIAMENTO, balance=D(100000), monthly_rate=D("0.023")),
        Debt(name="cartão", kind=DebtKind.CARTAO_ROTATIVO, balance=D(200), monthly_rate=D("0.12")),
    ]
    p = propose(state(cash="5000", expenses="1000", debts=debts), Policy(core=core()))
    assert [(a.rule, a.amount) for a in p.allocations] == [
        ("1-divida-cara", D("200.00")), ("1b-reserva-inicial", D("1000.00")), ("1-divida-cara", D("3800.00"))]
    # Com a reserva inicial já feita, vai tudo para a dívida.
    p = propose(state(cash="5000", reserve="1000", expenses="1000", debts=debts[:1]), Policy(core=core()))
    assert [a.rule for a in p.allocations] == ["1-divida-cara"]


def test_divida_barata_nao_recebe_amortizacao():
    # 0,5% a.m. ~ 6,2% a.a. < Selic líquida de 15% * 0,85 = 12,75%
    debts = [Debt(name="financiamento", kind=DebtKind.FINANCIAMENTO, balance=D(50000), monthly_rate=D("0.005"))]
    p = propose(state(cash="500", reserve="6000", debts=debts), Policy(core=core()))
    assert all(a.rule != "1-divida-cara" for a in p.allocations)
    assert any("financiamento" in n for n in p.notes)


def test_reserva_vem_antes_do_nucleo():
    p = propose(state(cash="500", reserve="5800", expenses="1000"), Policy(core=core()))
    assert p.allocations[0].rule == "2-reserva"
    assert p.allocations[0].amount == D("200.00")
    assert {a.rule for a in p.allocations[1:]} == {"3-nucleo"}
    assert p.total_allocated == D("500.00")


def test_nucleo_direciona_para_classe_mais_abaixo_do_alvo():
    c = core()
    c[0].current_value = D(5000)  # renda fixa já acima do alvo
    c[1].current_value = D(1000)
    c[2].current_value = D(0)
    p = propose(state(cash="1000", reserve="6000"), Policy(core=c))
    dest = {a.destination.split(" via")[0]: a.amount for a in p.allocations}
    assert "núcleo: renda_fixa_ipca" not in dest
    assert dest["núcleo: acoes_global"] > dest.get("núcleo: acoes_brasil", D(0))
    assert p.total_allocated == D("1000.00")


def test_sobra_pequena_aguarda():
    p = propose(state(cash="20", reserve="6000"), Policy(core=core()))
    assert len(p.allocations) == 1
    assert p.allocations[0].rule == "4-aguardar"


def test_dados_velhos_geram_alerta_sem_alocacao():
    p = propose(state(m=macro(ref=date(2026, 11, 1))), Policy(core=core()))
    assert p.status == "alerta"
    assert p.allocations == []


def test_deterministico():
    s, pol = state(cash="777.77"), Policy(core=core())
    a, b = propose(s, pol), propose(s, pol)
    assert a.model_dump() == b.model_dump()


def test_nunca_aloca_mais_que_o_disponivel():
    debts = [Debt(name="cartão", kind=DebtKind.CARTAO_ROTATIVO, balance=D(10000), monthly_rate=D("0.12"))]
    p = propose(state(cash="123.45", debts=debts), Policy(core=core()))
    assert p.total_allocated == D("123.45")


def test_pesos_do_nucleo_devem_somar_um():
    c = core()
    c[0].target_weight = D("0.9")
    with pytest.raises(ValueError):
        Policy(core=c)
