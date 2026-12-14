# Evidências · issue 206

Parte t3 da missão 201. Sem captura de tela: o navegador não foi aberto.

O orquestrador não ofereceu link autenticado de preview. A rota local é `/catalisadores` (Cloudflare Access: 403 sem token, 200 com token). Em produção o prefixo conhecido do painel é `https://investir.mnrs.com.br/catalisadores`.

## O que o dono olha

1. Data e status: `28 abr 2027` com Confirmado, `30 jun 2027` com Inferido, e o selo `Vencido, sem confirmação`.
2. Fonte e links: `CVM IPE` e `SEC EDGAR`, `/empresas/WEGE3`, `/empresas/MSFT`, `/teses/{id}` só quando a tese existe, e o hash SHA-256 da evidência. `FANT3` fica sem link.
3. Estado vazio e menu a 390 px: sem tese vigente o menu não tem Catalisadores; a rota direta explica o pré-requisito. O CSS já quebra o menu (`flex-wrap`, sem `overflow-x` escondido; cabeçalho deixa de ser sticky até 960 px). Não houve medição em viewport.

## Amostra

Dados artificiais da mesma rodada, sem download. Transcrição em `amostra.txt`.

- Access sem token: 403. Com token: 200.
- Menu sem adoção: oito áreas, sem Catalisadores. Com registro vigente e calendário legível: Catalisadores entre Gestoras e Laboratório.
- Briefing (`resumo_para_voz`), 376 caracteres, termina em «Não é recomendação.»: Confirmado 28 abr 2027 (CVM IPE, WEGE3); Inferido 30 jun 2027 (prazo de falsificador, WEGE3). A lista traz também SEC EDGAR em 15 ago 2027 (MSFT). Lacuna: 1 prazo vencido, sem confirmação.

## Testes

Aceite focado, antes do ajuste de horizonte de 365 dias:

```
uv run pytest -q --tb=line tests/test_terminal.py tests/test_web.py tests/test_teses.py tests/test_catalisadores.py
213 passed, 1 warning in 52.52s
```

O teste de voz foi reexecutado depois do horizonte: 1 passed.

Suíte completa, depois do horizonte:

```
uv run pytest -q
1077 passed, 1 skipped, 1 warning in 235.44s (0:03:55)
exit 0
```

Saída integral em `pytest-completo.txt`.

`git diff --check`: ok.
`python3 scripts/checar_pr.py --base mission/201`: ok (0 ocorrências de segredo).
