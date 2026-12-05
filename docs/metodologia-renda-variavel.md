# Metodologia de renda variável (rv-0.1.0)

Ordena ações, FIIs e ETFs para estudo. Não é recomendação de compra. Toda nota é reproduzível a
partir de dados públicos e de fórmulas descritas aqui; pesos foram fixados antes de qualquer
backtest e só mudam numa nova versão.

## Regras contra "AI slop"

1. Todo número exibido traz fonte e data do dado.
2. Nenhuma frase opinativa sem a métrica que a sustenta ao lado.
3. Nota é percentil explicável: dá para ver de onde veio cada parte.
4. Teses de agentes ficam separadas dos números, com premissas, probabilidade e critério de invalidação.
5. Toda lista mostra a referência passiva (BOVA11 para ações, IFIX via XFIX11 para FIIs) com as mesmas métricas.

## O que aproveitamos da Aportou (e o que não)

Lido em 3/12/2026: [metodologia](https://aportou.com.br/metodologia), [preço-teto](https://aportou.com.br/calculadora/preco-teto), [Aportou Score](https://aportou.com.br/ranking/redentia-score), [FIIs](https://aportou.com.br/rankings/fiis), [teses](https://aportou.com.br/teses).

| Item da Aportou | Decisão | Motivo |
| --- | --- | --- |
| Preço-teto de Graham √(22,5 × LPA × VPA) | Exibir como referência | Conhecido e simples, mas penaliza setores inteiros (bancos, serviços) e ignora crescimento |
| Preço-teto de Bazin (dividendo 12m / 6%) | Exibir como referência | Útil para renda; 6% é arbitrário e não acompanha a Selic |
| Score por presença em 15 rankings top 50 | Não usar | Conta posições, mistura tamanho com qualidade e satura raramente; trocamos por percentis por métrica |
| Ranking de FII só por DY 12m | Não usar sozinho | DY alto isolado atrai distribuição não recorrente e fundos que destroem valor patrimonial |
| "Teses" com convicção gerada por IA sem critério publicado | Não usar | Opaco; nossas teses exigem premissas, probabilidade e invalidação, e ficam no histórico |
| Exclusão de momentum | Divergimos | Momentum tem evidência ampla, inclusive no Brasil; usamos 12-1, não movimentos de curto prazo |
| Fontes primárias (CVM, B3, BCB) e determinismo | Adotar | Igual ao nosso princípio |

## Ações

- **Qualidade**: ROE, margem líquida, ROIC (ou lucro bruto / ativo total, Novy-Marx 2013, com dados da CVM), dívida bruta / PL (menor melhor).
- **Valor**: lucro 12m / valor de mercado, EBIT / EV, PL / valor de mercado.
- **Financeiras** (bancos, seguradoras, holdings): só ROE, earnings yield e book-to-market.
- Percentis dentro do setor CVM quando há ao menos 5 empresas.
- **Técnico**: momentum 12-1, tendência (acima da MM200), volatilidade 1 ano (menor melhor), drawdown 1 ano.
- Nota final = média simples de qualidade, valor e técnico (pesos iguais por nota parcial).
- A nota "fundamentalista" exibida no painel é a média das parciais não técnicas; "setorial" é o percentil da nota final dentro do setor.

## FIIs

- **Valor**: P/VP (menor melhor), DY 12m.
- **Qualidade** (dados do Fundamentus): FFO yield, vacância (menor melhor), quantidade de imóveis.
- **Escala**: valor de mercado.
- **Consistência** (quando o informe mensal da CVM estiver coletado): meses com distribuição em 12, estabilidade do DY mensal, número de cotistas.
- Alertas: menos de 100 cotistas (isenção de IR, Lei 11.033/2004); DY 12m acima de 25%.
- Percentis dentro do segmento (tijolo, papel, híbrido, FoF).
- Nota final = média simples das notas parciais disponíveis (valor, qualidade, escala, técnico).

## ETFs

Sem nota fundamentalista. Exibir índice de referência, taxa de administração, liquidez e técnico.

## Filtros de entrada

Liquidez média diária de 60 pregões: ações R$ 1 milhão, FIIs R$ 500 mil, ETFs R$ 300 mil.
Sem 60 pregões de preços ou sem base para uma nota técnica e (salvo ETFs) fundamentalista, a coleta
não gera nota. O frescor e a proveniência da última coleta são exigidas pela política de RV.

## Limitações declaradas

- Preços do COTAHIST não incluem proventos; o técnico é retorno de preço.
- Desdobramentos e grupamentos são detectados por heurística (salto com razão de fração simples) até termos eventos corporativos oficiais.
- Sem backtest ainda: os pesos são a priori. A validação segue a seção 6 do documento de decisões (walk-forward, Deflated Sharpe, PBO).
