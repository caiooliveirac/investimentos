# Evidências da issue #122 (missão #117 · t1 — leitor automático de cartas)

## Escopo entregue

1. **Executores CLI de custo zero (`src/investir/pesquisa/debate.py` e `src/investir/teses/leitor_cartas.py`):**
   - `rodar_claude` e `rodar_codex` passaram a aceitar `binario: str | None = None`, com padrão `INVESTIR_CLAUDE_BIN` (`claude`) e `INVESTIR_CODEX_BIN` (`codex`), preservando compatibilidade com todas as chamadas existentes.
   - Adicionado `rodar_gemini(prompt, esquema, modelo=None, timeout=900, binario=None)` usando o CLI `gemini` (`INVESTIR_GEMINI_BIN` ou `gemini`) em `TemporaryDirectory` isolado, modo não interativo/somente leitura (`-p`, `-o json`, `--approval-mode plan`) e validação estrita do JSON contra o esquema em Python, sem cliente de API paga.
   - Descoberta de provedor em `leitor_cartas.py` (`--provedor` / `INVESTIR_LEITOR_CARTAS_LLM`: `auto | claude | codex | gemini | nenhum`), tentando `claude -> codex -> gemini` em `auto` via `INVESTIR_*_BIN` ou `shutil.which`, com injeção de `executor` para testes determinísticos.

2. **Banco de auditoria só-acréscimo (`$INVESTIR_HOME/teses/leitor_cartas.sqlite`):**
   - `PRAGMA journal_mode = DELETE` (seguro para `mode=ro` sem criar `-wal`/`-shm`).
   - Tabelas `execucoes`, `documentos_lidos`, `chamadas_modelo`, `descartes`, `lacunas` e `esquema`.
   - Triggers `BEFORE DELETE` e `BEFORE UPDATE` em todas as tabelas filhas; em `execucoes`, bloqueio de `DELETE`, bloqueio de `UPDATE` em campos imutáveis (`id`, `inicio`, `dia_local`, `provedor`, `prompt_versao`, `teto_docs_dia`, `teto_chamadas_dia`), bloqueio de atualização sem encerrar `fim`/`status` e bloqueio de reescrita após encerramento (`OLD.fim IS NOT NULL`).
   - Funções de leitura pura (`abrir_leitura`, `resumo_operacional`, `uso_hoje`, `ultimas_lacunas`, `descartes_recentes`, `descartes_por_motivo`) que nunca criam arquivos nem diretórios quando o banco não existe.

3. **Seleção, isolamento contra prompt injection, validação mecânica e importação (`src/investir/teses/leitor_cartas.py`):**
   - Leitura `mode=ro` de `gestoras/fontes.sqlite` (`pendentes_de_leitura` em rodízio por gestora), ignorando `(documento, artefato_sha256)` já concluídos (`importada`, `sem_candidatos`, `todos_descartados`) na mesma `PROMPT_VERSAO`. Documentos em `erro_modelo` ou `teto` voltam à fila.
   - Falha fechada com lacuna `base_ausente` e `status='falhou'` quando `fontes.sqlite` ou `mercado.sqlite` (`emissores` populada) estão ausentes.
   - Divisão de textos longos por `[página N]` com 1 página de sobreposição e fallback por parágrafo.
   - Prompt isolado com `terminal.modelos.DIRETIVA` e `terminal.modelos.embrulhar(...)`, lista de `teses.modelo.METRICAS`, tickers sugeridos e permissão explícita para zero teses (`{"candidatos": []}`).
   - Validação mecânica em 8 camadas (`esquema_invalido`, `sha256_divergente`, `ticker_fora_emissores`, `empresa_nao_citada` incluindo detecção de associação trocada, `trecho_invalido`, `trecho_nao_encontrado`, `injecao_suspeita`, `premissas_insuficientes`, `sem_premissa_mensuravel`, `sem_invalidacao_numerica`, `duplicada_oficina`).
   - Preenchimento opcional de `emissor` (`cvm:` / `sec:`) via `pesquisa.sqlite` em `mode=ro`, preservação estrita de julgamento humano (`probabilidade=None`, `revisar_em=None`), cópia JSON segura (sem sobrescrita e sem path traversal) em `$INVESTIR_HOME/teses/importadas/AAAA-MM-DD/<slug>.json` e importação em `teses/teses.sqlite` via `oficina.criar` sem tocar `investir.sqlite`.

4. **Tetos diários, falhas e CLI (`src/investir/teses/cli.py`):**
   - Tetos diários por dia civil em `America/Bahia` (`INVESTIR_LEITOR_CARTAS_TETO_DOCS_DIA=5`, `INVESTIR_LEITOR_CARTAS_TETO_CHAMADAS_DIA=10`), configuráveis por variáveis de ambiente (falha fechada se inválidas) e flags CLI.
   - Subcomandos `investir-teses ler-cartas` (`--limite-docs`, `--por-gestora`, `--teto-docs-dia`, `--teto-chamadas-dia`, `--max-segundos`, `--provedor`, `--modelo`, `--resumo`) e `investir-teses leitor-status`.
   - Falha de modelo, esquema inválido, base ausente ou ausência de CLI nunca retornam `status='ok'` (saída `1` em `falhou`/`sem_modelo`, `parcial` quando outros documentos concluíram).

## Comandos executados e resultados

Ambiente: container descartável sem acesso à VPS, sem credenciais e sem chamadas de rede ou CLIs reais (todos os testes usam `INVESTIR_HOME` em `tmp_path` e executores/subprocesses simulados).

- Base: `origin/mission/117` (`b98f4f1`)
- Commits de código/testes verificados: `61ba32b`, `f6904ee`

| Verificação | Comando | Resultado |
|---|---|---|
| Testes focados | `uv run pytest -q tests/test_leitor_cartas.py tests/test_teses.py tests/test_pesquisa.py` | **92 passed** (23,07s) |
| Suíte completa | `uv run pytest -q` | **724 passed, 1 skipped** (537,09s) |
| Diff e segredos | `git diff --check && python3 scripts/checar_pr.py --base origin/mission/117` | `git diff --check: ok`; 661 arquivos, **0 ocorrências** |

## Controles negativos verificados em teste

- Todos os motivos de descarte mecânico (`esquema_invalido`, `sha256_divergente`, `ticker_fora_emissores`, `empresa_nao_citada` incluindo associação trocada, `trecho_invalido`, `trecho_nao_encontrado`, `injecao_suspeita`, `premissas_insuficientes`, `sem_premissa_mensuravel`, `sem_invalidacao_numerica`, `duplicada_oficina`).
- Prompt injection no trecho e na frase de contexto, além de saneamento de delimitadores `<<<FIM_DADOS>>>` / `<<<DADOS_NAO_CONFIAVEIS>>>` e caracteres invisíveis.
- Falha fechada com variáveis de teto inválidas, `fontes.sqlite` ausente, `mercado.sqlite` ausente ou `emissores` vazia, artefato adulterado e `provedor=nenhum` / nenhum CLI disponível.
- Virada de dia em `America/Bahia` (`2026-12-07T02:30:00+00:00` ainda bloqueado pelo teto de `2026-12-06`; `2026-12-07T03:05:00+00:00` libera o dia `2026-12-07`).
- Triggers só-acréscimo em `execucoes` (bloqueio de `DELETE`, de alteração de campos imutáveis, de atualização sem encerrar `fim` e de reescrita após encerramento) e em todas as tabelas filhas.
- Leitura pura (`abrir_leitura`, `uso_hoje`, `ultimas_lacunas`, `descartes_recentes`, `resumo_operacional`, `investir-teses leitor-status`) sem criar diretórios ou arquivos quando `INVESTIR_HOME` não existe.
- Proteção contra path traversal e contra sobrescrita em `teses/importadas/AAAA-MM-DD/`.
- Nenhuma escrita em `investir.sqlite`, `src/investir/gestoras/teses/` inalterado e `INVESTIR_LLM=nenhum` preservado nos demais pipelines.

## Limitações e pendências

- **Aceite em produção — aguarda operador:** execução real com wrappers CLI instalados no servidor (`claude`, `codex` ou `gemini`), instalação do timer systemd e exposição no painel/saúde (escopo da parte `t2` / issue #123), além da revisão independente (`t3`).
- A validação de `rodar_claude`, `rodar_codex` e `rodar_gemini` aqui foi executada contra `subprocess.run` simulado (sem consumir cotas nem acessar sessões autenticadas reais).
