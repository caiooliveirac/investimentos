# Evidências — issue #189 (revisão da Oficina M6, missão #162)

Parte t3 da missão #162. Revisão adversarial do diff de t1 (#167) e t2 (#183) contra a base `de4b1da`, com correção cirúrgica, testes de regressão e a demonstração offline.

O relatório consolidado da missão, a lista de conferência visual e o HTML offline estão em `docs/evidencias/issue-162/README.md` e `docs/evidencias/issue-162/html/`.

SHA do código em que a suíte completa rodou: `43e6011ce5cd004149fe93e7ad6145c5077cf710`.

Status: **aguarda operador**. Sem deploy manual.

## Achados corrigidos

- SQLite ilegível (`DatabaseError` na abertura) deixava de cair no `except OperationalError` e respondia 500 em `/empresas` e na leitura de temas. A abertura só de leitura trata esse tipo exato como fonte ausente e fecha a conexão.
- JSON quebrado em `itens.tickers` / `payload`, em `nos.tickers` e num evento da memória derrubava o Radar ou a ficha. A leitura devolve vazio ou ignora a linha.
- Tema, citação e rótulo de artefato escapam HTML. Link de origem e de tema só saem se o caminho interno é seguro. `javascript:` não vira `href`. O campo avançado da citação continua nascendo recolhido.
- O bloco da Oficina no Radar respeita `max-width: 100%` para 390px.

`verificar`, `conferir_citacao`, `app.py` (`Guarda`), `deploy/investir-web.service`, `leitor_cartas.py`, `servico.py` e o menu Catalisadores/Laboratório não foram alterados.

## Comandos e resultados

```text
uv run pytest -q tests/test_teses.py tests/test_radar.py tests/test_web.py tests/test_leitor_cartas.py
250 passed, 1 warning in 69.22s

uv run pytest -q
953 passed, 1 skipped, 1 warning in 462.06s (0:07:42)

git diff --check
limpo (exit 0)

python3 scripts/checar_pr.py --base origin/main
git diff --check: ok · 732 arquivos; 0 ocorrências.

uv run python docs/evidencias/issue-162/gerar_demo.py
cinco HTML em docs/evidencias/issue-162/html/, sem navegador e sem rede
```

Controles negativos cobertos por essa suíte focada: 403 sem Access, 405 com origem externa e com `Origin: null`, 400 para documento inexistente ou adulterado sem versão nova, ideia sem papel, reenvio sem duplicar (também depois de editar) e GET que não cria `$INVESTIR_HOME`.

## Conferência visual

Nenhuma captura de tela em navegador headless foi executada, conforme a regra operacional de 05/12/2026. O dono confere pelo preview, no computador e em 390×844. A lista curta está na seção homônima de `docs/evidencias/issue-162/README.md`.

Rotas: `/radar/ideia/{id}` com papel e sem papel, `/empresas/{ticker}`, `/teses/{id}`, `/teses/{id}/editar`.

HTML offline: `radar-ideia-com-papel.html`, `radar-ideia-sem-papel.html`, `empresas-WEGE3.html`, `teses-1.html`, `teses-1-editar.html`.
