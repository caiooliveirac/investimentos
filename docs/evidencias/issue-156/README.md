# Revisão adversarial independente — issue #156 (parte t5 da missão #147 / M5 determinística)

Esta revisão auditou adversariamente todo o diff contra `origin/main` entregue pelas partes
`t1` (#148), `t2` (#149), `t3` (#153) e `t4` (#150) da missão #147, confrontando cada módulo
com os critérios de aceite 1, 2, 3 e 5 da M5 (`docs/missoes-propostas.md`) e com `AGENTS.md`.

As evidências consolidadas da missão (suíte focada, suíte completa, `checar_pr.py`, demonstração
reproduzível offline BR/EUA fora dos pilotos, controles negativos, limitações e checklist visual)
estão em [../issue-147/README.md](../issue-147/README.md).

## Achados da revisão adversarial e correções aplicadas

### 1. Incompatibilidades críticas entre t4 e os contratos reais de t1 e t2 (quebra em integração)

Como `t4` foi desenvolvida em paralelo antes de `t1` e `t2` pousarem em `mission/147`, havia
cinco quebras reais de integração na branch unificada:

1. **`web/empresa_pesquisa.py::_ler_pacote` rejeitava todos os pacotes congelados válidos de t1**
   - *Achado*: `dossie.ler_pacote_ate(ticker)` devolve `tuple[Path, dict] | None`, mas `_ler_pacote`
     esperava um `dict` direto e rejeitava qualquer pacote válido com `"formato inesperado"`. Além
     disso, quando havia apenas um pacote com data-base futura (`> hoje`), `ler_pacote_ate` devolvia
     `None` e o fallback `arqs[-1]` lia e exibia o pacote futuro sem filtro de data.
   - *Correção*: desempacotar `(arq, p)` no contrato de `dossie.ler_pacote_ate(ticker, em)`, nunca
     exibir pacotes de base futura (gerando lacuna explícita quando só existir base futura) e manter
     o diagnóstico de pacote ilegível ou com hash adulterado sem exibir números.
2. **`web/empresa_pesquisa.py` importava o módulo inexistente `investir.terminal.ingestao_sec` e consultava `INVESTIR_SEC_UA` no processo web**
   - *Achado*: o módulo real de `t2` é `investir.pesquisa.ingestao_sec`. O import errado anulava
     `estado_cik(cp, cf, cik)`. O fallback lia `pedidos_sec` procurando uma coluna `estado` inexistente
     no esquema de `t2` (transformando pedidos pendentes em `nao_solicitado` e causando 8 erros em
     `tests/test_web.py::pesquisa_demo`) e ignorava `ingestao_sec_execucoes`. Pior em produção: sem
     pedido na fila, o fallback chamava `sec_contato.contato()` dentro do processo web (`investir-web.service`),
     que não carrega `/etc/investir/radar.env`, rotulando indevidamente toda empresa EUA não solicitada
     como `bloqueada_config`.
   - *Correção*: consumir diretamente `investir.pesquisa.ingestao_sec.estado_cik(cp, cf, cik)`, validar
     CIK via `sec.validar_cik`, remover o fallback com `sec_contato.contato()` no processo web e
     atualizar `tests/test_web.py` para o esquema real de `t2` (`fila.pedir_sec` e `ingestao_sec_execucoes`).
3. **`web/empresa_pesquisa.py::_url_edgar` chamava `sec.url_documento_edgar` com argumentos invertidos**
   - *Achado*: chamava `fn(documento, cik)` em vez de `url_documento_edgar(cik, accn)`, falhando
     sempre na validação e caindo no fallback manual sem validação estrita de CIK.
   - *Correção*: validar formulário (`FORMS`), extrair `accn` e chamar `sec.url_documento_edgar(cik, accn)`.
4. **`web/empresa_pesquisa.py` ignorava campos e unidades reais do pacote congelado de t1**
   - *Achado*:
     - Unidade `fracao_ao_ano` (`crescimento_5a`, `g_terminal`, `wacc_inicial`, `wacc_terminal`,
       `roic_terminal`) caía em `f_mult`, renderizando `0,1x` em vez de `12,0% a.a.`.
     - `_avisos_pit` não lia `point_in_time["limitacoes"]` (chave de `t1`), ocultando avisos de
       Damodaran, CVM versão única e frames SEC.
     - `_dcf_view` não lia `aplicabilidade["ressalva_setor"]` (chave de `t1`), ocultando ressalvas de
       commodity e concessão regulada.
     - `_lacunas` não lia `cobertura["ausentes"]` (chave de `t1`).
   - *Correção*: formatar `fracao_ao_ano` como `% a.a.` e `razao` como múltiplo; ler `limitacoes`,
     `aplicabilidade.ressalva_setor`, `preco.fonte`, `cobertura.ausentes` e diagnóstico quando TIR é `None`.
5. **Ordem de resolução de emissor, escolha de fato anual vs trimestral, XSS e triagem futura no painel**
   - *Achado*:
     - `carregar_pesquisa_empresa` fechava `pesquisa.sqlite` antes de ler o pacote congelado; para
       emissores CVM sem `tickers` gravados em `emissores` e fora do grafo/universo, `emissor` só era
       descoberto após fechar o banco, deixando a tabela de fatos vazia.
     - `f = fs[-1]` sobre `fatos.conhecidos` (ordenado por `(f.fim, f.inicio)`) escolhia o trimestre
       isolado de 3 meses (`10-01..12-31`) em vez do exercício anual de 12 meses (`01-01..12-31`)
       quando ambos compartilhavam o mesmo `fim`.
     - `web/terminal.py::empresa` derivava `emissor` de `nos.id` em vez da coluna `nos.emissor`.
     - `bloco_dcf` interpolava `v["amostra"]` no HTML sem `e(...)` (vetor potencial de XSS caso
       pacote corrompido trouxesse string não numérica).
     - `_ultima_triagem` não filtrava `data_base <= hoje`.
     - `carregar_pesquisa_empresa` lia todos os registros de `artefatos` em memória em vez de consultar
       apenas os hashes dos fatos exibidos.
   - *Correção*: ler pacote antes da consulta de fatos, escolher fluxos por `max(fs, key=lambda f: (f.fim, f.meses or 0))`
     e saldos por `inicio is None`, usar `n.get("emissor")` em `web/terminal.py`, escapar `v["amostra"]`,
     filtrar `data_base <= hoje` em `_ultima_triagem`, usar `quote(l.ticker)` em `paginas_mercado.py` e
     buscar apenas os `sha256` dos fatos selecionados.

### 2. Brechas de validação de CIK, point-in-time e robustez na pesquisa e no terminal

6. **CIK inválido aceito/sanitizado silenciosamente fora da fila SEC**
   - *Achado*: `dossie._normalizar_emissor("sec:123abc")` ou `"sec:-1"` extraía os dígitos soltos
     em vez de rejeitar CIK inválido; `terminal/modelo.py::DocumentoSEC` aceitava `"0"`, `"0000000000"`
     e dígitos Unicode; `taxa_base.series_us` não validava `x["cik"]` e sobrescrevia a variável `em`.
   - *Correção*: validar estritamente via `sec.validar_cik` em `dossie._normalizar_emissor`,
     `DocumentoSEC` e `taxa_base.series_us`; rejeitar código CVM `<= 0`/não numérico em `_normalizar_emissor`;
     capturar `ValueError` em `pesquisa/cli.py::_empresa`.
7. **`taxa_base.series_us` quebrava `dossie.montar` EUA na data atual sem `INVESTIR_SEC_UA`**
   - *Achado*: em `em == date.today()`, `sec.frame` levantava `sec_contato.ErroConfiguracaoSEC`,
     que não era capturado por `except RuntimeError:` em `series_us`, impedindo a geração do pacote
     EUA mesmo quando fatos e preço registrado já estavam disponíveis localmente.
   - *Correção*: capturar `sec_contato.ErroConfiguracaoSEC` em `series_us`, interromper imediatamente
     sem novas tentativas (logando apenas o motivo tipado, sem UA) e devolver amostra vazia para que
     `dossie.montar` siga com lacuna declarada de taxa-base vazia.
8. **Ajustes cirúrgicos de correção numérica e point-in-time**
   - `dossie.py`: aceitar `em: date | None = None` em `resolver_empresa` (repassado por `pesquisa/cli.py`
     e `pesquisa/ferramentas.py`), restringir atributos do `mercado.sqlite` B3 a candidatos `cvm:`/`b3:`,
     exigir `receita TTM > 0` em `montar` e formatar `_fmt_porte_tb` sem arredondar `500 mi` para `R$ 0 bi`.
   - `triagem.py::itens_radar`: proteger `percentil_taxa_base`, `roic_medio` e `spread_roic_wacc`
     contra `None` (ex.: crescimento `0,0%` com taxa-base vazia).
   - `mercado.py::preco_registrado`: exigir `math.isfinite(valor) and valor > 0`.
   - `valuation.py::reverso`: verificar também a borda superior `validos[-1]` quando `y == 0`.
   - `terminal/agentes.py`: passar `setor` do universo em `pedir_sec_sob_demanda` e sinalizar
     `(última carga; não histórica)` em `risco` quando `em < date.today()`.
   - `teses/evidencia.py::Dados.triagem`: ignorar arquivos de triagem sem `data_base` ISO válida.

## Regressões adicionadas na t5

- `tests/test_web.py::test_ficha_pesquisa_integracao_real_t1_t2_futuro_xss_e_anual` (+ atualização de `pesquisa_demo` e `test_empresa_eua_sem_fatos_mostra_estado_sec_e_lacuna` para o contrato real de t2).
- `tests/test_pesquisa.py::test_revisao_t5_cik_invalido_series_us_sem_ua_porte_e_borda`.
- `tests/test_triagem.py::test_itens_radar_aceita_crescimento_zero_sem_percentil_taxa_base`.
- `tests/test_ingestao_sec.py::test_revisao_t5_cik_invalido_rejeitado_em_documento_sec_e_cli`.
- `tests/test_terminal_descoberta.py::test_revisao_t5_triagem_sem_data_base_ignorada_e_risco_liquidez_historica`.

## Limitações e pendências registradas (não alteradas por contrato)

- **Critério 4 da M5 (interpretação por IA com 12 perguntas públicas)**: intencionalmente não
  implementado; permanece pendente da M4 e de autorização explícita do mantenedor (`chamadas_llm == 0`).
- **Aceite operacional em produção (VPS)**: **aguarda operador** — testes locais e demonstração
  com fixtures sintéticas não substituem conferência na VPS de `INVESTIR_SEC_UA` privado, units/timers
  (`investir-pesquisa-sec.{service,timer}`), ingestão SEC ao vivo e link público em produção.
- **Observação pré-existente herdada**: `exemplos/cadeias/saude-br.json` (issue #24) contém a frase
  negada `"não caracteriza venda de exames à operadora"`; nenhuma palavra proibida de recomendação
  foi introduzida pela M5.
