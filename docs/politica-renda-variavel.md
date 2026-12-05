# Política de renda variável (rv-pol-0.2.0)

Define quanto do patrimônio pode ir para seleção ativa de ações e FIIs, de que tamanho cada posição
pode ficar, quando uma tese habilita compra e quando ela precisa ser revista. Os parâmetros ficam em
`politica.json`, chave `renda_variavel`, e toda mudança gera uma nova versão.

## Estrutura

| Camada | O que é | Limite |
| --- | --- | --- |
| Núcleo | ETFs amplos e Tesouro, pesos-alvo da política | rebalanceado por aporte |
| Satélite | Ações e FIIs escolhidos por tese | até 20% do patrimônio investido |
| Por aporte | Parte de cada aporte que pode ir ao satélite | até 30% do aporte |
| Por posição | Peso de um ativo no investido | ação 5%, FII 5%, ETF setorial 10% |
| Por setor | Peso de um setor de ações dentro do satélite | 25% (avaliado com 4 ou mais posições) |
| Por segmento de FII | Peso de um segmento (Logística, Papel...) dentro do satélite | 40% |

Por quê: carteiras simples e diversificadas costumam empatar ou vencer as otimizadas fora da amostra
(DeMiguel, Garlappi e Uppal, 2009). Pessoa física que concentra e opera muito tende a render menos
(Barber e Odean, 2000). O satélite limitado deixa espaço para aprender com teses sem pôr o patrimônio
em risco por um erro só.

## Entrada: quando uma tese fica "apta"

Todas as condições abaixo, verificadas por `estado_tese`:

1. A tese tem ticker, premissas, probabilidade, horizonte e critério de invalidação mensurável.
2. Pelo menos 1 contestação registrada por outro agente (rodada cega).
3. Nota total na pontuação rv de pelo menos 0,70 (os 30% melhores, mais ou menos).
4. Nenhum alerta bloqueante: prejuízo, patrimônio líquido negativo, liquidez insuficiente, DY acima de 25%, sem fundamentos.
5. Passaram 24 horas desde o registro (período de reflexão).
6. Nota e insumos frescos, conforme a regra de pregão abaixo.

Só então a cascata pode destinar parte do aporte ao ativo, sempre a tese apta de maior nota, dentro
dos limites. A compra continua humana. Depois de comprar, registre com `registrar_operacao`, ligando à tese.

## Revisão e saída: gatilhos

`verificar_politica_rv` (e o ritual diário) avalia a carteira e grava cada gatilho uma vez a cada 30 dias:

| Gatilho | Condição | O que fazer |
| --- | --- | --- |
| `queda_preco` | preço 25% abaixo do preço médio | revisar a tese: a premissa mudou ou só o preço? |
| `nota_baixa` | nota abaixo de 0,40 em 2 leituras seguidas | revisar; sem nova evidência, parar de aportar |
| `revisao_periodica` | 90 dias sem revisão | registrar `revisar_tese` com veredito |
| `horizonte_vencido` | horizonte da tese atingido | registrar o resultado (entra na calibração) |
| `limite_posicao` | posição acima de 1,5 vez o limite | parar de aportar; vender só o excesso se passar de 2 vezes |
| `limite_setor` | setor ou segmento acima do limite | direcionar aportes para outros setores |
| `sem_tese` | posição sem tese ligada | registrar a tese ou decidir sair |

Não há stop automático: vender é decisão humana, tem custo fiscal e, em horizonte longo, stops
mecânicos não têm evidência sólida a favor. A saída é decidida pela tese: critério de invalidação
atingido ou revisão com veredito "invalidada".

## Memória longitudinal

Eventos só de acréscimo, encadeados por hash:

- `tese` (com `tickers` e `origem`, por exemplo do Radar), `contestacao`, `revisao` (reafirmada, enfraquecida ou invalidada), `resultado`
- `operacao`: compra ou venda executada pelo humano, ligada à tese
- `gatilho`: gatilho disparado pela política, com a versão da política

`acompanhamento(ticker)` monta a linha do tempo do ativo: teses, debate, operações, gatilhos, posição
e histórico de notas da tabela `pontuacao`.

## Frescor da nota

`MAX_ATRASO_PREGOES = 1`: a nota e o técnico/cotação de cada ativo devem corresponder ao último pregão presente em `precos`, tolerando até um dia útil de atraso em relação ao dia atual (America/Bahia, sem inventar feriados); ações e FIIs também exigem retrato de fundamentos dentro dessa tolerância e sucesso das fontes exigidas na última coleta (ETFs só técnico). A nota vencida é preservada com sua data mas não habilita entrada.

### Consulta de saúde do mercado

`investir.mercado.frescor.saude_mercado(caminho=None, hoje=None)` é uma leitura sem HTML nem rede.
Retorna `status` da última rodada completa de coleta (`sem-dados`, `iniciada`, `ok`, `parcial` ou `erro`),
`ultima_tentativa`, `ultimo_sucesso` (último resultado `ok`, ambos ISO em UTC), `ultimo_pregao`,
`data_notas` (mais recente) e `datas_notas` (datas distintas das últimas notas por ativo), `notas_frescas`
(verdadeiro somente com pelo menos uma nota e nenhuma nota antiga), contagens em `notas` (frescas,
antigas, sem_nota) e `fontes` (estado, última tentativa e último sucesso de cada fonte, inclusive pontuação).
O frescor é recalculado na leitura: uma rodada bem-sucedida no passado não implica notas frescas hoje.
Ativos excluídos por liquidez ou sem base não são representados como nota zero. O resultado de pontuação
é considerado parcial se pontuar algum ativo e houver uma lacuna além da exclusão normal por liquidez.
Notas anteriores à validação de proveniência continuam legíveis como antigas até nova coleta válida.
