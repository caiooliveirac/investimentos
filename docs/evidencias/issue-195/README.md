# Evidências — Issue #195 (M7 · t2: mudanças materiais, validador de provas e guidance vs realizado)

- **Missão:** #192 (M7, recorte determinístico e sem modelo — parte `t2`, critério 2 determinístico)
- **Branch:** `agente/195-implementar-extracao-de-mudancas-materia` (base `origin/mission/192`, commit `39beda4`)
- **Commit do código e testes:** `a503d4a`
- **Ambiente de verificação:** sandbox local descartável (`$INVESTIR_HOME` temporário), sem rede, `INVESTIR_LLM=nenhum` (`chamadas_modelo=0`). Não se trata de aceite operacional em produção (aguarda integração, deploy via atualizador automático e conferência do operador).

## Artefatos nesta pasta

- `testes-resumo.txt`: comandos exatos e resultados das execuções de testes (bateria focada dos critérios de aceite, suíte completa e verificações estáticas/PR).
- `verificacao.json`: saída reprodutível de execução sintética offline exercitando extração nas 4 categorias materiais (`riscos`, `guidance`, `receita_geografia`, `arrendamentos`), propagação de `secoes_nao_lidas` sob `max_secoes=1`, controle negativo via `terminal.leitor.validar_mudancas_secao` e comparação point-in-time de guidance contra `pesquisa.fatos`.

## Cobertura de requisitos e controles negativos comprovados

1. **Contratos Pydantic fechados (`extra='forbid'`, herdando de `teses.modelo.Registro`):**
   - `ProvaSecao`, `MudancaMaterial`, `GuidanceInformado`, `ComparacaoGuidance`, `RecusaMudanca`, `LacunaDocumento`, `ResultadoValidacao`, `ResultadoAnaliseMateriais`.
   - Rejeitam campos extras, `NaN`/`Inf`, booleanos em campos numéricos, hashes fora de 64 hex, datas fora do ISO `YYYY-MM-DD`, períodos invertidos e faixas de guidance incompletas/invertidas.
2. **Validador mecânico (`pesquisa.mudancas.validar_mudancas` e ponte `terminal.leitor.validar_mudancas_secao`):**
   - Nunca levanta exceção solta por payload malformado: converte JSON malformado, `NaN`/`Infinity`, payload não-dict/não-lista, chave/campo extra, tamanho acima de `SAIDA_MAX` (`16_000` bytes), tipo/categoria desconhecida, hash ou data inválidos em `RecusaMudanca(codigo='saida_invalida')` + `LacunaDocumento`.
   - `citacao_fora_de_contexto`: recusa trecho inexistente na seção declarada (`secao_id`) mesmo quando presente em outra seção do documento, página fora de `[pagina_inicio, pagina_fim]` em seções paginadas, `pagina=None` em seção paginada ou página declarada em seção não paginada.
   - `contexto_suspeito`: recusa trecho, parágrafo/frase vizinha (incluindo ofuscação por caracteres zero-width/bidi) ou campo `contexto` com padrões de prompt injection PT/EN consistentes com `terminal/leitor.py:SUSPEITO`.
   - `hash_incompativel` e `periodo_incompativel`: recusa divergência de `artefato_sha256`, período/publicação da prova contra a versão ou granularidades incompatíveis entre versões (ex.: DFP anual vs ITR trimestral).
   - `numero_nao_consta`: confere valores declarados contra o trecho literal respeitando formato BR (`1.234,5`), US (`1,234.5`), percentuais (`%`/`percent`/`por cento`), escalas explícitas (`mil`/`milhões`/`bilhões`/`thousand`/`million`/`billion`), faixas compartilhadas e sinais negativos; rejeita números inferidos, erro de escala e datas confundidas com valores; para `derivado=True`, exige `regra_calculo`, `entradas_sha` (64 hex) e ambas as provas conferidas.
   - `unidade_ausente_ou_ambigua`: recusa item numérico sem unidade explícita e verificável no trecho/seção ou com divergência entre unidade do item e unidade da prova.
3. **Extrator determinístico sobre diff (`pesquisa.mudancas.analisar_diff_materiais`):**
   - Extrai mudanças em `riscos` (sempre `unidade='texto'`, nunca inventando número), `guidance` (só cria `GuidanceInformado` quando há métrica, número, unidade/escala e período explícitos; caso contrário abre `guidance_sem_numero` ou `periodo_ou_unidade_ambiguos`), `receita_geografia` e `arrendamentos` (IFRS 16 / ASC 842; ausência ou ambiguidade vira `metrica_ambigua_ou_ausente`).
   - Propaga `secoes_nao_lidas` (tanto do `diff_versoes` quanto de `max_secoes` próprio) como lacunas `secao_nao_lida`.
   - Toda mudança extraída passa obrigatoriamente por `validar_mudancas(...)` antes de ser devolvida.
4. **Comparação point-in-time de guidance (`pesquisa.mudancas.comparar_guidance_com_realizado`):**
   - Consulta `fatos.conhecidos(c_pesq, guidance.emissor, guidance.metrica, em)` (`publicado_em <= em` e `fim <= em`).
   - Compara somente com fato de mesmo período exato `(inicio, fim)` e mesma unidade (`BRL`/`USD`/`fracao`/`%`); devolve `aguardando_realizado`, `periodo_incompativel`, `unidade_incompativel` ou `metrica_indisponivel` com `realizado=None` e lacuna explícita nos demais casos.
   - Quando compatível, produz `fato_id`, `publicado_em_realizado`, `dentro_da_faixa`, `desvio_absoluto`, `desvio_pct`, `regra_calculo` e `entradas_sha` determinísticos.
5. **Interoperabilidade com `teses.evidencia` e guardas do terminal:**
   - Trechos e páginas gerados por `pesquisa.documentos` + `pesquisa.mudancas` em PDF multipágina e HTML foram verificados em `teses.evidencia.localizar`, `pagina_do_trecho` e `conferir_citacao` (`tests/test_teses.py`).
   - `terminal.leitor.validar_mudancas_secao` opera com 0 chamadas de modelo (`INVESTIR_LLM` desligado) mantendo `leitor.validar`, `leitor.extrair_arestas` e `test_terminal_nao_importa_cascata_nem_estado` intactos (`tests/test_terminal_descoberta.py`).
