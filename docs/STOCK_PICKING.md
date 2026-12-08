# Stock picking — protocolo de research v0.3 (implementado)

Complementa SPEC.md; não altera a cascata financeira. Pesquisa não autoriza alocação: dívida cara e reserva
vêm antes, e toda tese de pesquisa (schema v2) fica **bloqueada** na política de renda variável até haver
verificação independente registrada (`research_status = "verificada"`).

## Pergunta de investimento

A empresa é boa, mas **o que o preço já exige dela?** E com que frequência empresas parecidas entregaram isso?

## Arquitetura (o que existe no código)

```
fonte primária ──► artefato (sha256) ──► fato point-in-time ──► métrica com fórmula
  CVM DFP/ITR        pesquisa/brutos      pesquisa.sqlite         (ids dos fatos)
  SEC companyfacts                                                        │
  B3/Yahoo, FRED, Tesouro, Damodaran ──► série com artefato ──────────────┤
                                                                          ▼
                     taxa-base (CVM/SEC, corte transversal) ──► dossiê congelado (hash)
                                                                │  DCF, DCF reverso, sensibilidade,
                                                                │  cenários, falsificadores, lacunas
                                                                ▼
                 proponente ──┐  mesmo pacote, processos isolados, sem ferramentas
                 cético ──────┘  hash das respostas gravado antes da rodada 2
                                                                ▼
                 árbitro mecânico: refs existem? número bate? premissa válida? motor recalcula
                                                                ▼
                 memória só de acréscimo: evento `dossie` + `tese` v2 (pending) + `contestacao`
                                                                ▼
                 investing (site): exportação redigida, sem nada pessoal
```

| Módulo | Faz |
|---|---|
| `pesquisa/artefatos.py` | Baixa com cache, limite de ritmo (SEC 4 req/s), UA declarado (`INVESTIR_SEC_UA` obrigatório e válido para SEC, sem fallback), falha fechada; guarda pelo sha256 e detecta adulteração na leitura |
| `pesquisa/cvm.py` | DFP/ITR consolidados: contas de código fixo (3.01, 3.05, 1.01.01, 2.01.04, 6.01, 7.04.01…), capex e dividendos por linha do DFC (cada linha guardada), ações em circulação (composição do capital); data de publicação = `DT_RECEB` |
| `pesquisa/sec.py` | companyfacts XBRL com tags em ordem de preferência, `filed` como data de publicação, arrendamentos financeiros e capex por arrendamento separados; frames para a taxa-base |
| `pesquisa/fatos.py` | Consulta "o que se sabia em D" (reapresentação só aparece depois de publicada) e TTM = anual + acumulado − acumulado anterior (nunca soma trimestre solto) |
| `pesquisa/mercado.py` | Preço (COTAHIST via mercado.sqlite; Yahoo para EUA), rf (FRED DGS10; Tesouro Prefixado ~10a), inflação implícita (Prefixado × IPCA+), Damodaran (ERP/CRP por país; β desalavancado, margens e ROC por indústria), cada dado com a edição real do artefato usado |
| `pesquisa/taxa_base.py` | Distribuição de CAGR de receita (5 e 10 anos) e de margem EBIT sustentada, por porte, a partir de **todas** as companhias da CVM (desde 2014) e dos frames da SEC (janela anual de 2014 até o ano anterior ao da consulta; ano sem frame vira lacuna declarada, não erro nem zero) |
| `pesquisa/valuation.py` | FCFF em 10 anos com convergência de crescimento, margem, imposto e WACC; terminal com reinvestimento = g/ROIC; DCF reverso por grade + bisseção (informa sem solução / soluções múltiplas); sensibilidade; WACC (Hamada) |
| `pesquisa/dossie.py` | Monta o pacote: histórico, TTM, balanço, múltiplos, custo de capital com proveniência, premissas por **regras mecânicas declaradas**, valuation, reverso, taxa-base do implícito, cenários, falsificadores checáveis, lacunas; hash do pacote |
| `pesquisa/debate.py` | Claude × Codex (fornecedores diferentes), esquema JSON obrigatório, compromisso por hash, contestação por id, árbitro mecânico, custo |
| `pesquisa/ferramentas.py` | MCP: `pesquisa_fatos`, `pesquisa_dossie`, `pesquisa_dcf`, `pesquisa_reverso`, `pesquisa_debate`, `pesquisa_falsificadores` |
| `pesquisa/cli.py` | `investir-pesquisa ingerir|taxa-base|dossie|debate|falsificadores|exportar` |
| `pesquisa/exportar.py` | JSON público para o investing (só empresa e mercado) |

## O que mudou em relação à proposta do PR #4 (e por quê)

| Proposta do PR | Problema | O que fizemos |
|---|---|---|
| Evidência = URL + trecho digitados pelo modelo; `raw_sha256` opcional, nunca conferido | O modelo pode inventar o número e o trecho; o hash não é verificado | Evidência é **dado ingerido**: fato com artefato (sha256 conferido na leitura), documento, data de publicação e localizador (arquivo + código da conta/tag). Modelo só cita ids |
| Cenários com `fair_value` informado pelo modelo | "Opinião bem escrita" com número de aparência precisa | Modelo propõe **premissas** (`julgamentos`); o motor determinístico calcula. Cenários do pacote vêm de regras (p25/p75 da taxa-base, pior/melhor margem) |
| Invalidação com `threshold` em texto livre | Não é checável | Falsificador em DSL (`métrica`, `operador`, `limiar`, `periodo_fim_minimo`, `checar_ate`) avaliado contra os fatos quando sai o balanço: `pendente / disparou / nao_disparou / atrasado` |
| Debate com `rodada_cega` declarada | Flag não prova isolamento | Processos separados, sem ferramentas, respostas em memória até as duas terminarem, hash gravado na memória antes da rodada 2 (teste garante a ordem) |
| Consenso de analistas / "o que o preço exige" em texto | Sem número | DCF reverso em 4 variáveis (crescimento, margem, WACC, vendas/capital) + **taxa-base** do crescimento implícito |
| Damodaran como referência de premissas | OK, mas média setorial não é valor | Usado para β, ERP/CRP e ROC setorial, cada célula com artefato e localizador |
| Tese v2 gravada como `tese` com `ticker` (singular) | A política de RV lia como "sem ticker"; se ganhasse `tickers`, podia virar **apta** com 1 contestação e entrar no satélite da cascata sem verificação; o painel mostrava "0% em 36 meses" | `tickers` preenchido e **bloqueio explícito** de teses v2 sem `research_status = verificada` em `rv.politica.estado_tese`; painel mostra papel/veredito/status |
| Base `main` | O código em produção está em `claude/project-thread-9cuvz9` (radar, RV, painel) | Implementação feita sobre o branch de produção (merge limpo do PR) |

Alternativas consideradas e não adotadas agora: brapi (conveniência paga para fundamentos; CVM cobre o necessário de
graça), Monte Carlo sobre premissas (a sensibilidade em grade + reverso já mostram o que importa sem fingir distribuição),
regressão de β por ação (1 ano de preços do Yahoo é pouco; β setorial desalavancado é mais estável), Financial Modeling
Prep/Polygon (pagos), consenso de analistas (sem fonte licenciada).

## Prova de funcionamento: dois dossiês reais (data-base 03/12/2026)

| | WEGE3 (CVM 5410) | MSFT (CIK 789019) |
|---|---|---|
| Preço | R$ 48,63 (COTAHIST 02/12; Yahoo confere) | US$ 467,11 (Yahoo 03/12) |
| TTM (3T26 / 1T FY27) | receita R$ 40,7 bi, EBIT R$ 7,9 bi | receita US$ 346,4 bi, EBIT US$ 163,2 bi |
| WACC mecânico | 20,9% (BRL; rf sem risco 12,1% + β 1,20 × ERP 7,5%, λ = 1) | 10,6% (rf 5,07% + β 1,29 × ERP 4,46%) |
| Caso-base | R$ 11,89 | US$ 227 |
| Crescimento 5a que o preço exige | 52%/ano (0,4% das janelas de empresas BR > R$ 10 bi chegaram lá) | 29%/ano (0 de 368 janelas de empresas EUA > US$ 50 bi) |
| WACC que o preço aceita | 10,9% (abaixo do rf em BRL) | 7,4% |
| Achado que o pacote expõe | λ (exposição da receita ao risco-país) e o rf brasileiro dominam: a divergência é de taxa de desconto, não de operação; 9M26 com receita, EBIT e FCO menores que 9M25 e capex maior | capex de IA: vendas/capital marginal 0,41, capex TTM US$ 136 bi + US$ 21 bi via arrendamento financeiro (fora do capex de caixa), arrendamento financeiro US$ 71 bi > dívida US$ 35 bi |
| Debate | proponente (Claude) e cético (Codex) → "cara"; melhor caso do proponente, calculado pelo motor: R$ 34 | proponente (Codex) e cético (Claude) → "cara"; melhor caso do proponente: US$ 451 (18% a.a., margem 49%, vendas/capital 0,75) |

Os papéis foram trocados entre os dois dossiês para separar fornecedor de papel.

## Validações feitas

- **Fontes**: preço da WEG no COTAHIST = Yahoo (48,63). TTM da MSFT reconcilia com a soma dos trimestres
  (o 4º trimestre não é marcado no 10-K; derivado = anual − 9 meses). Fundamentus diverge da CVM para a WEG (margem EBIT
  20,7% vs 19,4%; EV/EBIT 23,9 vs 25,7; período e base não publicados): fica registrado, CVM prevalece, nada é média.
- **Cálculos**: teste do 1º ano e do terminal feitos à mão; reverso recupera a premissa usada (4 variáveis); sem solução é
  dito; crescimento que destrói valor (ROIC marginal < WACC) é detectado.
- **Point-in-time**: reapresentação só aparece após publicada; TTM não mistura trimestre isolado com acumulado.
- **Isolamento**: teste garante que o compromisso (hash) das duas respostas está na memória antes da rodada 2.
- **Cascata**: teste garante que tese v2 com 3 contestações e nota 0,99 continua bloqueada; a pesquisa não importa estado
  pessoal nem a cascata.

## Custos medidos (03/12/2026)

- Dados: zero. CVM, SEC, FRED, Tesouro, Damodaran e COTAHIST são gratuitos. Download inicial ~255 MB (CVM 234 MB);
  re-coleta: DFP/ITR semanal, companyfacts diário.
- Debate: os dois CLIs rodam nas assinaturas existentes (custo marginal zero). Referência de custo de lista informado pelo
  Claude Code: US$ 0,90 (WEGE3) e US$ 1,13 (MSFT) por debate de 2 rodadas (~40–67 mil tokens de entrada por chamada).
  Codex: ~48–61 mil tokens de entrada por chamada. Tempo: ~2–3 min por debate.
- Nenhum serviço pago foi habilitado.

## Limitações declaradas

- CVM aberta guarda só a versão mais recente de cada documento (data de publicação dessa versão).
- Arrendamentos IFRS 16 sem conta fixa na CVM: quando a companhia não usa 2.01.04.03/2.02.01.03, ficam fora da dívida.
- Receita por geografia não é ingerida (λ = 1 é conservador e está no pacote com alternativas λ = 0 / 0,5).
- Taxa-base com viés de sobrevivência, crescimento nominal e janelas sobrepostas; aquisições contam como crescimento.
- ERP do Damodaran é da edição do artefato coletado (data de atualização declarada na página ou, na falta, a primeira coleta do sha256, rotulada 'edição coletada em AAAA-MM-DD'); rf é do dia.
- Preço da MSFT de fonte única não oficial.
- Bancos, seguradoras e FIIs precisam de outro método (não cobertos).

## Próximos incrementos

1. Ingestão de notas explicativas/release (receita por geografia → λ medido; arrendamentos da CVM).
2. Agendamento: `investir-pesquisa ingerir` semanal e `falsificadores` após cada ITR, com gatilho na memória.
3. Calibração: Brier score das probabilidades por modelo quando os falsificadores vencerem (dez/2027).
4. Backtest walk-forward do reverso + taxa-base (point-in-time já suportado).

## Triagem do mercado e convicção de gestoras (v0.4)

`investir-pesquisa semanal` (executa convicção e triagem com ingestão CVM, nessa ordem, e registra a rodada; timer semanal `investir-pesquisa.timer`, sábado 07:30).

- **Universo**: ações com liquidez ≥ R$ 1 mi/dia, uma classe por companhia (a mais líquida), sem financeiras e holdings
  (FCFF não se aplica). Cada uma recebe o dossiê completo dos pilotos.
- **Qualidade** (percentis no universo, pesos iguais, mínimo 5 componentes): ROIC médio, estabilidade do ROIC, spread
  sobre o WACC, CAGR do FCF, anos com FCF positivo, conversão FCF/lucro, diluição, dívida líquida/EBIT, CAGR de receita.
- **Expectativa**: TIR implícita no preço com a operação do caso-base (DCF reverso no WACC) comparada ao WACC mecânico,
  e crescimento que o preço exige vs taxa-base. Quadrante "qualidade a preço que exige pouco" = nota ≥ 0,6 e TIR ≥ WACC.
- **Ressalva setorial** ao lado do número: commodities (receita segue preço) e concessões reguladas.
- **Ações em milhares**: a composição do capital da CVM não tem escala; conferimos pelo LPA da DFP (lucro dos
  controladores / LPA) e marcamos como incerta quando nada bate.
- **Convicção** (CDA, 24 meses, gestoras do radar): peso, meses seguidos, variação da quantidade em 6 meses ajustada por
  desdobramento, "comprou na fraqueza" (+20% de quantidade com preço −10%). Gestora em sigilo no mês atual usa a última
  carteira revelada (até 6 competências completas), marcada. Se o mês atual ou uma ponta da comparação estiver
  sob sigilo, não infere redução, zeragem ou aumento de quantidade. ZIP da CDA não é guardado (só hash e extrato).
  A [política de republicações](radar-fontes.md#republicações-da-cda-89) é comum ao Radar e à convicção:
  mês já visto pode mudar mesmo com a mesma lista de gestoras. A consulta e a triagem carregam hashes,
  versões, datas de extração/revalidação e a ressalva **não point-in-time**: não são backtest de dados conhecidos à época.
- **Radar**: tipo `qualidade`, um item por papel por mês para os destaques (quadrante bom, ou qualidade com ≥ 2 gestoras
  convictas ou compra na fraqueza). A reavaliação mensal atualiza somente itens ainda não triados; as decisões
  preservam o sinal e a versão originais.

Primeira rodada (03/12/2026): 151 empresas, 8 falhas declaradas (exercício não calendário, menos de 4 DFPs, holding),
19 no quadrante "qualidade a preço que exige pouco", 23 destaques.
