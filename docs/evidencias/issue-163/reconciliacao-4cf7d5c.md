# #163 — Reconciliação com a `main` (`4cf7d5c`, PR #191)

- **HEAD anterior da missão (`mission/163`):** `1a929b39ae965eeb861f6135f1810f599ca81806` (após integração anterior #186/#187)
- **Base `origin/main` integrada:** `4cf7d5ce31fc08612320f9145e53a2f47273ca9e` (PR #191 — missão #162, recorte sem modelo: do Radar e da empresa ao rascunho de tese)
- **Commit de merge (dois pais):** `4e100bb487a748a596ad04ca74ce434ef0a6fce6`

## Resolução de conflito e conferência das mesclagens automáticas

- **`tests/test_web.py` (único conflito de conteúdo):** ambos os lados adicionaram novos testes ao final do arquivo após `test_ficha_pesquisa_compatibilidade_pacotes_2027_fallback_e_legado`. Foram preservados os dois blocos na íntegra, sem alterar o conteúdo de nenhum teste: os 7 testes da missão #162 vindos da `main` primeiro, seguidos pelo bloco `# M6 critério 4 (issue #166)` (helper `_sem_details` e 6 funções de teste da missão #163). Os trechos auto-mesclados mais acima em `tests/test_web.py` (`test_navegacao_tem_as_nove_areas` e `test_caminhos_web_fecham_conexoes_inclusive_erros`) também foram conferidos.
- **`src/investir/web/static/painel.css` (auto-merge):** blocos disjuntos — `.ref-passiva` e a navegação móvel sem rolagem escondida (#163) coexistem com os estilos da Oficina de teses (`.tese-origem`, `.tese-temas`, `.campo-avancado` e responsividade de `.form-tese`, #162).
- **`src/investir/web/terminal.py` (auto-merge):** os rótulos de setor (`SETOR_ROTULO`, `_rotulo_setor`) e os blocos `<details>` recolhidos (`_detalhes_tecnicos`, formulário `Aprofundar` via `POST /desk/pedir`) da #163 coexistem sem colisão com as funções de temas/oficina (`_teses_e_rascunho_empresa`, `temas_da_empresa_na_conexao`, `html_tema` e botão `Criar/Abrir rascunho na Oficina` na ficha `/empresas/{ticker}`) da #162.
- **Delta contra `origin/main` (`4cf7d5c`):** restrito exclusivamente aos arquivos da missão #163, sem reversão de código da `main`, sem novas rotas de escrita, sem JavaScript novo e sem afrouxamento de autenticação Access, mesma origem ou permissões.

## Verificação executada

Ambiente descartável sem privilégio (`uid=1000`), fixtures artificiais e HTTP simulado, sem navegador nem acesso à rede de dependências (`UV_OFFLINE=1`).

| Comando | Resultado |
| --- | --- |
| `uv run pytest -q tests/test_web.py tests/test_rv.py tests/test_mercado.py tests/test_radar.py tests/test_teses.py` | **304 passed**, 1 warning em 54,98 s, exit 0 |
| `UV_OFFLINE=1 uv run pytest -q` | **1026 passed, 1 skipped**, 1 warning em 212,09 s (03:32), exit 0 — [saída](suite-completa.txt) |
| `git diff --check` e `git diff --check origin/main...HEAD` | Limpos, exit 0 |
| `python3 scripts/checar_pr.py --base origin/main` | 0 ocorrências, exit 0 — [saída](checar-pr.txt) |

O único aviso (`StarletteDeprecationWarning` de `httpx` no `TestClient`) é preexistente no repositório.

## Limitações e aceite

- Sem abertura de navegador (Playwright/Chromium) nem análise de imagens; conferência visual em computador e 390×844 e aceite operacional em produção **aguardam operador** (conforme checklist no [README da missão](README.md)).
