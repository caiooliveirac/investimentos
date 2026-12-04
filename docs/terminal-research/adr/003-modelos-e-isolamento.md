# ADR 003 · Modelos de linguagem, custo e isolamento de conteúdo externo

Estado: proposta (2026-12-04, missão #7, t4).

## Decisão
- Executor padrão `INVESTIR_LLM=nenhum`. Todas as entregas 1 e 2 funcionam sem modelo: intérprete por vocabulário, Scout, fundamentalista, auditor, risco e síntese são Python.
- Quando ligado, `claude` ou `codex` reusam `pesquisa/debate.py:rodar_claude` e `rodar_codex` (CLIs de assinatura, sem ferramentas e com sandbox somente leitura). Não há cliente de API paga.
- Cada chamada fica em `chamadas_modelo`: executor, modelo, tokens, latência, custo de lista, sha do prompt e da resposta, e se a resposta foi válida.
- Conteúdo externo só chega ao modelo pelo leitor isolado: texto saneado, delimitado e precedido da diretiva de dados. A saída é validada por esquema (≤ 16 KB, ≤ 30 itens). Trechos são conferidos literalmente no documento; pontas de aresta são restritas aos nós-alvo; números têm de constar do trecho. Só então o Python grava.

## Por quê
SPEC: custo zero sem aprovação, determinismo, número do motor. Referências (ideias, sem copiar código): três camadas da Anthropic FSI (Apache-2.0) e diretiva de dados da TradingAgents (Apache-2.0).

## Pendente
O Caio confirma se o uso das assinaturas pelos agentes do terminal está coberto pela aprovação já dada ao debate (arquitetura, seção 11, item 4).
