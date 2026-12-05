# Fontes do Radar: o que seguimos e por quê

Tudo aqui é gratuito e sem conta. A lista vive em `src/investir/radar/padrao.json`; o servidor pode sobrepor chaves em
`$INVESTIR_HOME/radar.json` (o resto continua vindo do padrão, então fonte nova no código chega sozinha).

## Critério de escolha

1. **Quem decide alocação fala primeiro.** Gestoras de ações com histórico longo e carta pública (as mesmas do CDA:
   Dynamo, Verde, SPX, Squadra, Alaska, Genoa, Guepardo, Encore, Atmos, IP, Real Investor...) pesam mais que
   comentaristas.
2. **Entrevista com gestor > opinião de influenciador.** Market Makers, Stock Pickers e Outliers entram inteiros
   (pelo RSS do podcast, para a mesma entrevista não contar duas vezes como convergência). Canais de opinião
   (Clube do Valor, Fundamentei, Tiago Reis, Sardinha) só entram quando o vídeo cita um papel, como `discussao`.
3. **Sem enchente.** Cada fonte tem teto por coleta (`max`) e janela (`dias`); notícias por papel viram uma ideia por
   dia com as manchetes, não uma por notícia. Brazil Journal só entra quando a matéria cita um ticker.
4. **Nada de raspar o que os termos proíbem.** Fóruns (Status Invest, Investidor10, ADVFN) e o X ficam de fora;
   o que vale de lá entra à mão (`radar_registrar`) ou, no caso do X, pela API paga se o Caio decidir.

## Lista atual (dez/2026)

| Fonte | Como | Tipo no feed |
|---|---|---|
| Google Notícias por gestora/gestor (21 buscas) | RSS de busca, 7 dias, até 5 por coleta | carta |
| Google Notícias por papel vigiado (teses, convergência, universo; até 15) | RSS de busca, 3 dias, 1 ideia/dia | discussao |
| Market Makers, Stock Pickers, Outliers | RSS do podcast, 14 dias, até 5 | carta |
| Verde, Encore, Kapitalo, Ibiuna (YouTube) | RSS do canal, sempre entra, 30 dias | carta |
| XP Asset, Clube do Valor, Fundamentei, Tiago Reis, Investidor Sardinha (YouTube) | RSS do canal, só se citar papel | discussao |
| Brazil Journal | RSS, 3 dias, só com ticker | mercado |
| Casas de análise: BTG, XP, Itaú BBA, Bradesco BBI, Safra, Genial, Empiricus, bancos estrangeiros (Google Notícias) e Money Times, InfoMoney, Seu Dinheiro, Genial Analisa (RSS) | só com ticker e verbo de recomendação (eleva, rebaixa, preço-alvo, inicia cobertura); a fonte vira o nome da casa citada | analise |
| Oaktree, Berkshire, Dynamo | página de cartas | carta |
| CVM CDA (17 gestoras), SEC 13F (7 gurus), fatos relevantes | ver README | gestora/guru/fato |

Sem canal oficial verificado (dez/2026): SPX (canal sem vínculo comprovado), Guepardo, Genoa, Dynamo, Squadra,
Absolute, Legacy. Eles aparecem pelas entrevistas nos podcasts e pelo Google Notícias.

## Como a lista se ajusta

Não esperamos meses de acompanhamento próprio. Cada fonte começa com um **peso** (0,8 a 1,2) que multiplica o sinal das
suas ideias no feed:

- **Gestoras: histórico público.** `investir-radar historico` pega o maior fundo de ações de cada gestora na CDA, lê a
  cota no Informe Diário da CVM e calcula o retorno ao ano em 1, 3 e 5 anos contra Ibovespa e CDI (BCB, série 12).
  Excesso médio de +5% a.a. sobre o Ibovespa vira peso 1,10; -5% a.a. vira 0,90. Roda uma vez por mês e aparece em
  "Histórico das gestoras" no /radar. O peso vale também para as notícias e vídeos da gestora.
- **Canais sem cota para medir:** peso inicial em `reputacao_inicial` no padrao.json, com o motivo. Entrevista com
  gestor pesa mais; quem vende assinatura ou mede alcance, e não acerto, pesa menos.
- **Placar próprio:** o retorno das ideias de cada fonte contra o BOVA11 desde o evento (/radar). Quando uma fonte
  tiver 10+ ideias com 30+ dias, o placar próprio prevalece; fonte com placar negativo, ou que você descarta quase
  sempre, sai da lista. A troca é feita pelo Claude sem perguntar, porque nada aqui custa dinheiro.

## Testado e descartado

- Substacks (Brazil Stocks, Socratic Loop, O Investidor): o Substack devolve 403 para o servidor (dez/2026).
- XP Asset como canal de gestora: 12 vídeos de produto na primeira coleta; agora só entra quando cita papel.
