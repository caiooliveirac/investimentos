# Evidências · Issue #260 (Missão #201 · `r5r5_req3_req4`)

Desambiguação de emissor explícito no briefing de voz, nos links de empresa de `/catalisadores` e na ficha `/empresas/{ticker}` (incluindo `pesquisa.sqlite`), além da separação entre confirmação e falta de prova no painel (lista, filtro `?estado=confirmado` e tabela `Histórico de estados` no detalhe).

## Referências

| Item | Valor |
| --- | --- |
| Branch | `agente/260-resolver-emissor-explicito-no-briefing-e` |
| Base `origin/main` | `cf13d2714f2544735e6167cff156836cb3a2871c` |
| Base `origin/mission/201` | `6264be6` |
| Commit de código e testes validado | `68003f5819b815f013de8e740739a8194ed019a7` |
| Ambiente | Container Ubuntu 24.04 sem privilégio, fixtures artificiais, sem navegador, sem rede real |

## Execuções registradas

| Arquivo | Comando | Resultado |
| --- | --- | --- |
| `focados-pytest.txt` | `uv run pytest -q tests/test_terminal.py tests/test_web.py tests/test_teses.py` | 209 passed, 1 warning (70,64 s), exit 0 |
| `reproduzir-req4.txt` | `uv run python docs/evidencias/issue-247/reproduzir_req4.py` | `REQ-4 OK` (inclui controle negativo 8-K negando data), exit 0 |
| `pytest-completo.txt` | `uv run pytest -q` | 1137 passed, 1 skipped, 1 warning (415,48 s), exit 0 |
| `checagens.txt` | `git diff --check`, `python3 scripts/checar_pr.py --base origin/main` e `--base origin/mission/201` | ok, 0 ocorrências, exit 0 |

## Controles positivos e negativos verificados

1. **REQ-3 · Briefing de voz (`src/investir/terminal/investigacoes.py`, `tests/test_terminal.py`):**
   - Dois emissores (`cvm:5410` BR e `sec:0000789019` EUA) compartilhando o ticker `SOFT`: `resumo_para_voz(c, inv=...)` usa apenas a identidade canônica explícita (`empresa:cvm:5410` / `empresa:sec:0000789019`) sem adicionar o ticker solto, isolando eventos e lacunas de cada emissor.
   - Fallback por ticker (`UNIQ`) mantido quando o candidato não informa identidade explícita.
   - Fala respeita limite de 400 caracteres, encerra em `Não é recomendação.` e não contém verbo de ordem.
2. **REQ-3 · Links e ficha `/empresas/{ticker}` (`src/investir/web/catalisadores.py`, `terminal.py`, `empresa_pesquisa.py`, `tests/test_web.py`):**
   - Quando o ticker está associado a mais de um emissor no índice, `/catalisadores` e `/catalisadores/{id}` geram `/empresas/{ticker}?emissor=<canonico>`; quando o ticker é único, mantêm `/empresas/{ticker}`.
   - Seguir cada link abre `/empresas/{ticker}?emissor=...` (200 com JWT, 403 sem JWT) exibindo apenas nome, identificador no cabeçalho, nós, universo, fatos, teses e investigações do emissor certo, sem cotação B3 nem pacote/triagem BR vazando para emissor `sec:`.
   - Controles negativos: 400 para `?emissor=` vazio/inválido (`""`, `abc`, `empresa:cvm:5410`, `sec:0`, `sec:12345678901`, `cvm:-1`); 404 para emissor inexistente ou de outro ticker mesmo havendo radar/mercado para o ticker.
3. **REQ-4 · Data negada em 8-K nunca vira `Confirmado` (`web/catalisadores.py`, `terminal/investigacoes.py`, `tests/test_terminal.py`, `tests/test_web.py`, `docs/evidencias/issue-247/reproduzir_req4.py`):**
   - Via coleta M7 e via registro forçado em `gc_estados`: fora de `Próximos`, fora de `?estado=confirmado`, fora de `catalisadores.eventos` no briefing, exibido como `Sem prova da data` (pílula `alerta`) no cabeçalho, nos metadados e na tabela `Histórico de estados` do detalhe, e reportado em `lacunas`.
4. **Interface sem navegador:**
   - Cabeçalhos de `/catalisadores`, `/catalisadores/{id}` e `/empresas/{ticker}?emissor=...` expõem título, identificador do emissor e selo de estado na primeira dobra; todas as tabelas permanecem dentro de `.tabela-rolagem.rolavel`.

## Limitações e pendências operacionais

- Execução feita sobre `origin/mission/201` (`6264be6`) em paralelo com as partes `#258` (`r5r5_req1_over`) e `#259` (`r5r5_req2_req4`); sem modificação dos arquivos dessas partes paralelas. O comportamento de defesa em profundidade nas superfícies consumidoras é compatível tanto antes quanto após a integração de `#259` em `mission/201`.
- Aceite operacional pós-integração na VPS **aguarda operador** (nada foi implantado; somente leitura no mundo financeiro; sem tese real registrada o menu de Catalisadores permanece oculto).
