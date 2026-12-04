# Terminal de research no painel web

O painel tem oito áreas no menu: Radar, Explorador, Empresas, Teses, Catalisadores, Laboratório, Patrimônio e Research Desk. As telas antigas continuam nas rotas de antes. Cada uma acende a área a que pertence no menu.

| Área | Rotas | Observação |
|---|---|---|
| Radar | `/radar`, `/radar/ideia/{id}` | sem mudança |
| Explorador | `/explorador` (`?q=`), `/explorador/tema/{id}` (`?data=&desde=`), `/explorador/relacao/{id}`, `/explorador/no/{id}`, `/evidencia/{id}` | só leitura |
| Empresas | `/empresas` (`?q=`), `/empresas/{ticker}`; `/mercado` e `/ativo/{ticker}` ficam na subnavegação | só leitura |
| Teses | `/teses` e subrotas | sem mudança |
| Catalisadores | `/catalisadores` | "em breve", com a descrição da entrega 5 |
| Laboratório | `/laboratorio` | "em breve", com a descrição da segunda fase |
| Patrimônio | `/` (Hoje), `/memoria`, `/politica`; `/patrimonio` → `/` | sem mudança no conteúdo |
| Research Desk | `/desk`, `/desk/{id}`, `/desk/descobrir?q=&universo=`; `/research…` → `/desk…` | só leitura |

As telas novas abrem com quatro blocos: o que mudou, por que importa, o que investigar e lacunas. Esses blocos são calculados a partir do banco do terminal, sem texto gerado por modelo. Todas as telas trazem o aviso de que o conteúdo não é recomendação.

O grafo é um SVG em camadas gerado no servidor, sem JavaScript e dentro da CSP atual. Ao lado do SVG há a mesma cadeia em forma de lista hierárquica, mais legível no celular. Cada relação mostra a situação (sustentada ou hipótese), a confiança com o motivo, a exposição quando foi divulgada e a data de publicação. Os códigos de evidência levam ao trecho literal, com fonte, localizador, datas, SHA-256 e contexto no documento.

## Escrita

O painel não grava no terminal. Os bancos do terminal, do radar e da oficina são abertos com `mode=ro`, e um teste confere que os bytes de `terminal.sqlite` não mudam. A rota `POST /desk/pedir`, prevista na arquitetura, ficou de fora: a escrita do painel na fila depende de decisão do dono (seção 11). Para abrir uma investigação, use a voz (`iniciar_investigacao`) ou `investir-terminal investigar`.

## Demonstração

```bash
export INVESTIR_HOME="$(mktemp -d)"
uv run python exemplos/painel/demo.py
INVESTIR_WEB_DEV=1 uv run investir-web     # http://127.0.0.1:8410
```

O script funciona sem rede. Ele importa as três sementes de `exemplos/cadeias`, carrega um universo mínimo com as empresas listadas do grafo e roda duas triagens. O setor vem do SIC ou do setor CVM. Receita e liquidez ficam vazias de propósito.
