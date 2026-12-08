# Evidências — issue #164 (t1 da missão #160): remover datas fixas do Damodaran e da taxa-base EUA

Branch: `agente/164-remover-datas-fixas-do-damodaran-e-da-ta` · IA: qwen · Data: 07/12/2026.

## O que foi verificado

1. **Edição do Damodaran por artefato** (`src/investir/pesquisa/mercado.py`): a constante
   `DATA_DAMODARAN` e o rótulo fixo `'Damodaran (NYU Stern), jan/2026'` foram removidos. Cada `Dado`
   gravado por `damodaran_linha` leva a edição real do seu artefato:
   - data de atualização declarada na página, extraída só do texto limpo anterior ao cabeçalho
     (`Industry Name`/`Country`), com rótulo explícito (`Date updated`, `Data updated`, `Last updated`,
     `Updated`, `As of`), formatos comuns (`5-Jan-27`, `5-Jan-2027`, `January 5, 2027`, `January 2027`,
     `Jan 2027`, `2027-01-05`, `2027-01`) e validação estrita via `datetime.date`; só saem datas
     normalizadas `YYYY-MM-DD`/`YYYY-MM` e rótulo padronizado (nunca texto cru do HTML);
   - sem data reconhecível na página: `coletado_em` da tabela `artefatos` pelo `sha256` (a primeira
     coleta daquele sha, preservada pelo `INSERT OR IGNORE` mesmo em re-coleta), com rótulo
     `'Damodaran (NYU Stern), edição coletada em AAAA-MM-DD'`;
   - `_MEMO` guarda por sha apenas o parsing puro; a data de coleta do fallback é lida da conexão a
     cada chamada (teste com segundo banco prova que não vaza data de outro banco).
2. **Regra point-in-time intacta** (M5/PR #158): `damodaran_disponivel_em(em, edicao, hoje)` recusa
   anacronismo (`em < edição`) e consulta histórica sem prova (`em < hoje`); falha fechada para edição
   vazia/inválida. Em `dossie.montar` a checagem é por artefato usado (`ctryprem.html`, `Betas.html`,
   `margin.html`, `EVA.html`), com limitações deduplicadas em `point_in_time.limitacoes`.
3. **Janela dinâmica da taxa-base EUA** (`taxa_base.py` + `dossie.py`): `range(2014, em.year)` sem teto
   fixo; `series_us_detalhe` distingue recusa histórica (sem tocar em `sec.frame`), bloqueio de
   configuração SEC (sem vazar o contato) e anos sem frame válido em nenhuma tag; ano ausente (ex.:
   `CY2026` com HTTP 404 em jan/2027) é excluído da amostra e vira lacuna explícita no pacote e na
   descrição `fonte_tb` — sem erro e sem imputar zero. `series_us` mantém a 2-tupla retrocompatível.
   Borda `em.year <= 2014`: janela vazia declarada, sem formatar janela invertida.
4. **Relógio injetável retrocompatível**: `artefatos.obter(agora=...)`, `sec.frame(agora=..., client=...)`,
   `mercado` (rf/Damodaran/Yahoo), `taxa_base.series_us[_detalhe](hoje=..., agora=..., client=...)` e
   `dossie.montar(hoje=..., agora=...)`. Defaults idênticos aos anteriores (`date.today()` local /
   `datetime.now(UTC)`); com relógio simulado, tudo propaga consistentemente (cache de 30 dias, coleta
   nova, `eh_historico`, disponibilidade Damodaran, frames).
5. **Pacotes congelados**: `dossie.reproduzir` continua puro; pacote legado (`data_damodaran: "2026-01"`,
   rótulo `'jan/2026'`) reproduz o mesmo hash em 2027 com tabela nova no banco; linhas antigas em
   `series` não são reetiquetadas (PK `(serie, data, artefato)`; edição nova vira linha nova).
6. **Proveniência por premissa**: cada premissa cita a edição da fonte que realmente usa (imposto →
   ctryprem; WACC → ctryprem + Betas; ROIC terminal → EVA); `custo_capital.data_damodaran` traz a edição
   mais recente quando diferem e `custo_capital.edicoes_damodaran` registra por arquivo data, origem
   (`pagina`/`coletado_em`), sha256 e rótulo.

## Comandos e resultados

- `uv run pytest -q tests/test_pesquisa.py tests/test_triagem.py` → **103 passed**
  ([testes-focados.txt](testes-focados.txt), com a lista dos 24 testes dos cenários i–iv).
- `uv run pytest -q` (suíte completa, uma vez ao final) → ver [suite-completa.txt](suite-completa.txt).
- `grep -rnE "DATA_DAMODARAN|jan/2026|min\(.*2026|2014[-–]2025" src/investir/pesquisa/ docs/STOCK_PICKING.md`
  → sem saída ([aceite-grep-e-check.txt](aceite-grep-e-check.txt)).
- `git diff --check` → limpo; `python3 scripts/checar_pr.py --base origin/main` →
  "git diff --check: ok · Segredos/dados locais: 723 arquivos; 0 ocorrências".
- `uv run pytest -q tests/test_web.py tests/test_terminal_descoberta.py` → **195 passed** (inclui o
  contrato da ficha web com a edição vinda do artefato e os fluxos Desk/SEC da M5).

## Cenários "Pronto quando" (relógio em 2027, HTTP simulado, zero rede real)

| Cenário | Testes em `tests/test_pesquisa.py` |
|---|---|
| (i) tabela nova recebe a própria edição, nunca 'jan/2026' | `test_damodaran_edicao_da_pagina_apos_cache_expirado`, `test_damodaran_formatos_de_data_edicao` (13 casos: texto, células `<td>`, formatos, datas inválidas, sem rótulo), `test_damodaran_sem_data_na_pagina_usa_primeira_coleta` (re-coleta preserva a 1ª coleta; segundo banco não contamina o memo), `test_dossie_2027_leva_edicao_real_por_artefato` (pacote com edições distintas por arquivo) |
| (ii) janela alcança CY2026; lacuna se o frame faltar | `test_taxa_base_eua_2027_alcanca_cy2026_ou_declara_lacuna[False/True]`, `test_dossie_eua_2027_janela_dinamica_e_lacuna_de_frame[False/True]` (404 em todas as tags → lacuna `CY2026`, sem erro nem zero) |
| (iii) pacote congelado reproduz o mesmo hash em 2027 | `test_pacote_congelado_legado_reproduz_em_2027_sem_reetiquetar` (banco com tabela nova; `reproduzir` sem banco nem rede; linhas antigas intactas) |
| (iv) consulta histórica recusa Damodaran e frames | `test_consulta_historica_em_2027_recusa_damodaran_e_frames` (anacronismo e sem prova; `sec.frame` monkeypatchado para falhar se tocado), `test_damodaran_sem_prova_historica` (atualizado, com falha fechada) |
| borda | `test_dossie_janela_vazia_em_2014_nao_inverte` (janela vazia, sem janela invertida nem frames) |

## Limitações e notas de desenho

- Dados 100% sintéticos em diretórios temporários; HTTP só via `httpx.MockTransport`; ritmo SEC sem
  dormir de verdade (`time.sleep` anulado no teste, padrão de `tests/test_ingestao_sec.py`).
- As páginas sintéticas do fixture declaram edição `'January 2026'` (dado artificial, não constante de
  código); `atualizado=None` exercita o fallback da primeira coleta.
- A extração da data da página só olha o texto anterior ao cabeçalho da tabela (título, cabeçalhos,
  parágrafos e linhas, com células unidas por espaço) e exige rótulo explícito de atualização: data
  solta no meio da tabela não é aceita como edição (falha fechada → primeira coleta).
- Semântica de cache pré-existente preservada: re-coleta de conteúdo idêntico após expiração preserva
  a primeira coleta (necessário para o rótulo) e por isso continua "expirada" — cada consulta revalida
  baixando de novo; 404 de frame SEC não é cacheado (ausência é reconfirmada a cada consulta).
- Seções históricas datadas de 03/12/2026 em `docs/STOCK_PICKING.md` e evidências de issues anteriores
  (ex.: issue-148) não foram alteradas: são registros do que foi verdade na época.
- Nada foi tocado em `valuation.py`, `sec_contato.py` nem nas guardas Yahoo/Fundamentus; nenhuma fonte
  nova; nenhum acesso à rede real; sem deploy.