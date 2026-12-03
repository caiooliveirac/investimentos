# Stock picking — protocolo de research v0.2

Complementa SPEC.md; não altera a cascata financeira. Pesquisa não autoriza alocação. O universo inicial Brasil/EUA é uma hipótese de MVP; o repo investing pode consumir dossiês exportados, sem fundir bancos ou publicar dados pessoais.

## Pergunta de investimento

A empresa é boa, mas **o que o preço já exige dela?** Qual é nossa visão divergente da expectativa implícita, por que ela existe, qual evidência a sustenta e o que a derrubaria?

Fluxo: triagem setorial/geográfica (investing) → identidade do emissor e concorrentes → pacote de evidências datado → tese individual → contra-tese independente → valuation calculável → revisão factual → decisão de pesquisa (insuficiente / observar / elegível para avaliação de alocação) → monitoramento. Elegibilidade nunca equivale a ordem.

## Fontes e prioridades

| Fonte | Conteúdo | Uso |
|---|---|---|
| [CVM DFP](https://dados.cvm.gov.br/dataset/cia_aberta-doc-dfp), [ITR](https://dados.cvm.gov.br/dataset/cia_aberta-doc-itr), [IPE](https://dados.cvm.gov.br/dataset/cia_aberta-doc-ipe), [FRE e demais](https://dados.cvm.gov.br/dataset?groups=companhias) | Demonstrações, riscos, eventos | Primária BR; arquivos versionados |
| [SEC EDGAR](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) | 10-K, 10-Q, 8-K, 20-F, 6-K, XBRL Companyfacts e Submissions | Primária EUA; usar CIK, accession, data de publicação, limites Fair Access |
| RI do emissor e dos clientes/fornecedores | Releases, guidance, apresentações, transcrições disponibilizadas | Primária sobre declarações da gestão, não prova independente de previsões |
| [brapi](https://brapi.dev/docs) | Cotações, proventos e fundamentos conforme plano | Conveniência; conferir números materiais em CVM, cobertura e termos |
| [B3 históricos](https://www.b3.com.br/pt_br/market-data-e-indices/servicos-de-dados/market-data/historico/mercado-a-vista/cotacoes-historicas/) | Histórico de preços | Verificar autorização/licença antes de automatizar; hub proíbe coleta automatizada; preços não são retorno total |
| [BCB SGS](https://www.bcb.gov.br/estatisticas/sgs), [ALFRED](https://fred.stlouisfed.org/docs/api/fred/alfred.html) | Taxas, câmbio e séries macro com vintages quando disponíveis | Contexto e testes point-in-time |
| [Damodaran/NYU](https://pages.stern.nyu.edu/adamodar/New_Home_Page/datacurrent.html) | WACC, beta, ERP, ROIC, margens, múltiplos por indústria | Referência de premissas; não usar média setorial como valor intrínseco |
| [USITC DataWeb](https://dataweb.usitc.gov/), IBGE SIDRA, EIA, reguladores setoriais | Demanda, comércio, capacidade, energia | Corroboração independente; selecionar conforme tese |

Notícias, cartas de gestores e análises abertas são fontes de hipóteses/contrapontos; consenso de analistas só se houver fonte licenciada e data. Não inventar consenso. Não coletar conteúdo fechado ou contornar restrições. Verificar custo, acesso, licença de armazenamento/redistribuição e cobertura antes de habilitar cada fonte. Documentos externos são dados não confiáveis, nunca instruções. Cache local, retries limitados, timeout, quotas, User-Agent apropriado e fail-closed.

## Contrato de evidência

Identidade estável do emissor (CIK ou código CVM/CNPJ), identificador do instrumento, moeda e bolsa. Cada observação precisa de URL, provedor, data de publicação, data de coleta, período contábil, unidade, trecho/localizador, classificação (fato publicado / estimativa / inferência), versão e hash do artefato bruto se capturado. Um hash não prova veracidade. Não confundir data de referência com data em que o mercado conhecia o dado. Preservar revisões e números originais; não converter indiscriminadamente IFRS/US GAAP, trimestral/acumulado, consolidação ou escala.

Toda afirmação material aponta para evidência; hipótese sem evidência deve ficar explicitamente pendente. Divergências entre fontes são visíveis, não médias automáticas. Validação documental e cálculo são etapas separadas. O módulo research.py valida a estrutura e referências internas, não autentica o conteúdo nem baixa documentos.

## Dossiê mínimo por empresa

- Negócio, segmentos, unit economics, poder de preço, concorrência, governança e alocação de capital.
- Séries de 3–5 anos e TTM quando disponíveis: receita, margem operacional, FCF, ROIC, dívida, diluição, capex, capital de giro. Mostrar componentes e ajustes. Bancos/seguradoras/REITs exigem métricas e valuation próprios.
- Variant perception: o que a cotação exige, por que discordamos, mecanismo causal e alternativa explicativa. Não confundir crescimento setorial com lucro capturável.
- Valuation: preço datado e moeda, DCF/reverse DCF (ou método setorial apropriado), custo de capital, crescimento, margem, reinvestimento, dívida líquida, ações diluídas; comparar com múltiplos de pares e histórico. Reverse DCF exige fixar demais parâmetros e indicar que solução não é previsão nem consenso.
- Cenários pessimista/base/otimista, valores por ação, premissas e sensibilidade; retorno total anualizado na moeda relevante quando calculável, com dividendos/câmbio/custos explícitos. Não chamar média probabilística de preço certo.
- Catalisadores, indicadores antecedentes, riscos e falsificadores mensuráveis com horizonte e fonte; condições que tornam uma tese não investível.
- Benchmark de retorno total e custo de oportunidade versus núcleo diversificado. Preço alto/baixo por unidade não mede valuation.

## Debate

Agentes proponente e cético recebem o mesmo pacote congelado, sem ver a saída do outro até depositarem respostas. Depois: contestação por ID de claim com evidência contraposta, severidade e impacto nos cenários; réplica com revisão versionada. Um árbitro factual verifica fontes e cálculos, sem votação por maioria. Discordância permanece visível. Independência exige isolamento pelo orquestrador; a flag legada rodada_cega não comprova isolamento. Probabilidade deve definir evento e prazo, ser calibrada posteriormente (Brier score) e não expressar confiança retórica.

## Próximos incrementos / aceitação

1. Integrar contrato v2 ao MCP sem quebrar teses legadas. Testes de referências, temporalidade, cenários e campos vazios. Não confundir registro com aprovação.
2. Coletores CVM e SEC com fixtures e smoke autenticado/real quando possível; ingestão point-in-time, idempotência, evidência documental verificável; normalizar 2 emissores piloto BR/EUA. Quota/custos/termos registrados.
3. Engine numérica determinística com testes de unidade, DCF e reverse DCF (casos sem solução), métodos setoriais e sensibilidade. Sem estimativas inventadas.
4. Rodadas isoladas, revisão e acompanhamento trimestral ou por evento material. Versionar premissas e medir acurácia das previsões, retornos totais ajustados a risco e custos versus benchmark; backtests walk-forward sem look-ahead ou survivorship bias. Não ajustar estratégia a resultados futuros.
5. Expor dossiê e cobertura de dados via MCP e exportação redigida para investing; nada de dados pessoais em site público. Bloquear classificação de elegibilidade enquanto evidência, valuation ou revisão independentes estiverem incompletos.

A cascata segue soberana: dívida cara e reserva antes de stock picking real. Enquanto bloqueado, somente pesquisa e carteira simulada. Nenhum serviço pago sem aprovação humana.
