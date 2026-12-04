# Teses guiadas (schema guiada-1)

A ideia é partir de quem já estudou a empresa, a gestora, sem herdar a convicção dela. A tese só vai
para a memória depois de passar por cinco etapas. A página `/teses` do painel mostra o que falta em cada uma.

| Etapa | O que é | Quem confere |
|---|---|---|
| 1. Fonte | Trecho **literal** da gestora (carta, entrevista, podcast) com URL, data e localizador. O documento é baixado e guardado pelo sha256 | `evidencia.conferir_citacao`: o trecho precisa aparecer no texto extraído. Paráfrase é aceita, mas marcada, e não vale como prova |
| 2. Premissas | A tese quebrada no que precisa ser verdade, cada premissa ligada ao trecho que a sustenta | Estrutura: pelo menos 2 premissas, cada uma com `medida` ou `como_verificar` |
| 3. Dados | Cada premissa com um número que a confere hoje: Fundamentus, técnico, fatos CVM, triagem (o que o preço exige) ou peso da gestora na CDA | `evidencia.verificar`: de pé, violada ou sem dado, com valor, data e fonte |
| 4. Debate | Otimista (Claude) contra cético (Codex) sobre o mesmo pacote, sem ferramentas, com compromisso por hash antes da rodada 2 | Juiz mecânico: só aceita argumento com referência existente, citação conferida e número que bate com o dado |
| 5. Invalidação e revisão | Condição numérica que derruba a tese, horizonte, probabilidade e data de revisão | Estrutura e avaliação diária contra os dados |

## Como montar uma tese (roteiro)

1. **Leia a gestora no original.** Baixe com `investir-teses fonte <url>` e procure o trecho com
   `investir-teses trecho <sha> <palavras>`. Copie o trecho exatamente como está.
2. **Separe fato de opinião.** "Receita cresceu 10,7%" é fato, e confere no ITR. "A execução vai continuar" é a
   aposta: é ela que vira premissa.
3. **Para cada aposta, pergunte que número mudaria se ela estiver errada.** Esse número é a `medida`. Se não
   existe número, diga em `como_verificar` que documento ou dado responderia.
4. **Confronte com o preço.** A triagem diz que crescimento o preço já exige, e quantas empresas parecidas
   entregaram isso. Uma tese boa a um preço que já exige tudo não é uma boa compra.
5. **Escreva a invalidação antes de comprar.** Use um número e um prazo. Sem isso, a tese não pode ser registrada.
6. **Rode o debate** (`investir-teses debate <id>`). Leia sobretudo os argumentos aceitos do cético e as
   premissas que o debate diz que faltam.
7. **Registre** pelo botão no painel. O serviço grava a versão na memória a cada 15 minutos, junto com as
   objeções aceitas pelo juiz como contestações. A tese ainda passa pela política de renda variável: nota
   mínima, reflexão de 24 horas e limites de posição.

## Onde fica

- `src/investir/teses/`: modelo, oficina (`teses.sqlite`, versões só de acréscimo), evidência, debate, CLI e MCP.
- Painel: `/teses`, `/teses/{id}`, `/teses/{id}/editar`. O painel grava só na oficina e não grava na memória.
- Memória: evento `tese` com `schema_version = "guiada-1"`, `versao_hash` e as citações com o estado
  da conferência. Uma versão nova registrada substitui a anterior, que passa a "encerrada".
- MCP: `teses_guiadas`, `tese_guiada`, `tese_guiada_salvar`, `tese_guiada_comentar`, `tese_metricas`,
  `tese_trechos`.
