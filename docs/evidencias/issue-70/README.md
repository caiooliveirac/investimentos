# Missão #70 (M1) — Evidências de verificação e pendências de produção

**Status em ambiente descartável (fixtures):** aprovado após revisão independente (issue #79).

**Status em produção:** **instalado, aguardando dados/medição** — nenhuma etapa abaixo substitui a conferência na VPS ou os dias consecutivos em produção.

## 1. Testes (critérios 1–3 e suíte completa)

Executados após as correções da revisão independente (issue #79), usando apenas dados artificiais e sem acesso a fontes reais. Saída completa em [`../issue-79/testes.txt`](../issue-79/testes.txt).

| Critério | Comando | Resultado |
| --- | --- | --- |
| Critério 1 (Hoje, Meus dados, cascata) | `uv run pytest -q tests/test_web.py tests/test_store_server.py tests/test_cascade.py` | **96 passed**, 1 warning (34,48 s) |
| Critério 2 (Mercado, notas, frescor, RV, deploy) | `uv run pytest -q tests/test_deploy.py tests/test_mercado.py tests/test_adaptador.py tests/test_rv.py` | **64 passed** (7,96 s) |
| Critério 3 (Radar, saúde operacional, auth, deploy) | `uv run pytest -q tests/test_radar.py tests/test_web.py tests/test_deploy.py tests/test_saude.py` | **158 passed**, 1 warning (43,87 s) |
| Suíte completa | `uv run pytest -q` | **384 passed**, 1 warning (90,74 s) |

O único aviso é a depreciação preexistente de `httpx` no `TestClient` da Starlette.

## 2. Demonstração cronometrada (dados artificiais)

Ambiente descartável (`INVESTIR_HOME` temporário), painel servido em loopback (`127.0.0.1`), BCB falso, Chromium headless sem GPU (renderização por software). Script reproduzível: [`../issue-79/demonstrar_m1.py`](../issue-79/demonstrar_m1.py).

**Preparo inicial (não contado no cronômetro da consulta diária):** salvar rascunho parcial em `/dados` → `investir-ritual` sai com código `3` (`incompleto`) e Hoje não mostra proposta; completar `/dados` → `investir-ritual` sai com código `0` (`ok`) e gera proposta atual (Satélite + Núcleo).

**Tarefa cronometrada:** *"conferir situação, data e falhas e achar uma pauta do Radar"*

| Passo | Tela | O que foi conferido | Tempo (navegação + renderização) | Captura |
| --- | --- | --- | ---: | --- |
| 1 | Hoje (`/`) | Proposta atual (Satélite + Núcleo e total), data da proposta/macro e aviso amarelo de saúde | 5,70 s | [demonstracao/hoje.png](demonstracao/hoje.png) |
| 2 | Saúde (`/saude/detalhe`) | 6 rotinas + fontes do Radar com tentativa × sucesso separados; falhas localizadas (`Mercado · notas` parcial; `Cartas e feeds` parcial; `Histórico de gestoras` falhou; `13F`/`X` desabilitados) | 4,74 s | [demonstracao/saude.png](demonstracao/saude.png) |
| 3 | Mercado (`/mercado?liq=0`) | Notas de `2026-12-04`, nota antiga (`VELH3`, `2026-12-03 · antiga`), ilíquido (`ILIQ3`) e sem base (`SEM3`), chip `Liquidez: Qualquer` preservado | 3,95 s | [demonstracao/mercado.png](demonstracao/mercado.png) |
| 4 | Radar (`/radar`) | Bloco `Fontes` com tentativa/sucesso e variáveis faltantes (`INVESTIR_SEC_UA`, `INVESTIR_X_BEARER`); pauta `FICT3` (`Sua tese`, 2 fontes convergentes e advogado do diabo) localizada no topo | 3,83 s | [demonstracao/radar.png](demonstracao/radar.png) |

- **Tempo total medido (carregamento + renderização das 4 telas):** **18,22 s** (4 passos).
- **Cabe em cinco minutos?** **Sim, com folga** — somando cerca de 1 a 2 minutos de leitura humana nas 4 telas, a rotina completa leva menos de 2,5 minutos (limite: 5 minutos).
- Capturas anteriores por parte preservadas em [`hoje/`](hoje/), [`radar/`](radar/) e [`saude/`](saude/); comparação visual detalhada em [`../issue-79/README.md`](../issue-79/README.md).

## 3. Pendente do operador / Caio — **instalado, aguardando dados/medição**

Após integração da branch `mission/70` na `main` e atualização automática via `deploy/investir-atualizar.sh`, ficam pendentes em produção (usar o checklist de `docs/roadmap/diagnostico.md`, seção *"Conferência na produção"*):

- [ ] **`systemd-analyze verify` na VPS** (`systemd-analyze` não está instalado no container de revisão): verificar `/etc/systemd/system/investir-*.{service,timer,path}`, timers ativos e `investir-ritual.path`, além de `curl -fsS http://127.0.0.1:8410/saude` (deve devolver apenas `ok`) e `/saude/detalhe` autenticado.
- [ ] **Preenchimento/revisão de Meus dados pelo Caio** em `/dados` (sem divulgar valores no Git ou em issues) e confirmação de que o ritual dispara automaticamente.
- [ ] **7 dias consecutivos de ritual válido** (proposta nova com dados completos e macro válido, inclusive propostas de aguardar) — **registrar apenas contagem e datas (`as_of`), nunca números de patrimônio**.
- [ ] **5 pregões consecutivos de notas atualizadas** após insumos válidos (conferindo `ultimo_pregao`, `data_notas` e contagens de frescas/antigas/sem nota em `/saude/detalhe` ou SQLite somente leitura).
- [ ] **Verificação opcional de fuso do servidor:** conferir o `TZ` do host da VPS (os timers usam `America/Bahia`, mas `date.today()` no ritual e no Hoje segue o fuso do sistema operacional; em UTC, entre 21h e 23h59 Bahia a data-base avança para o dia seguinte).
