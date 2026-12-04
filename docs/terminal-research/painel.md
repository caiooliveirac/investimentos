# Terminal de research no painel web

O painel tem nove áreas no menu, incluindo Gestoras e Catalisadores. As telas antigas continuam nas rotas de antes. Cada uma acende a área a que pertence no menu.

| Área | Rotas | Observação |
|---|---|---|
| Radar | `/radar`, `/radar/ideia/{id}` | sem mudança |
| Explorador | `/explorador` (`?q=`), `/explorador/tema/{id}` (`?data=&desde=`), `/explorador/relacao/{id}`, `/explorador/no/{id}`, `/evidencia/{id}` | só leitura |
| Empresas | `/empresas` (`?q=`), `/empresas/{ticker}`; `/mercado` e `/ativo/{ticker}` ficam na subnavegação | só leitura |
| Teses | `/teses` e subrotas | sem mudança |
| Gestoras | `/gestoras`, `/gestoras/ranking`, `/gestoras/{slug}`, `/gestoras/teses/{id}` | cobertura por fonte, ranking por mandato, histórico e evidências |
| Catalisadores | `/catalisadores`, `/catalisadores/{id}` | agenda por empresa, origem, intervalo, estado e evidência |
| Laboratório | `/laboratorio` | "em breve", com a descrição da segunda fase |
| Patrimônio | `/` (Hoje), `/memoria`, `/politica`; `/patrimonio` → `/` | sem mudança no conteúdo |
| Research Desk | `/desk`, `/desk/{id}`, `/desk/descobrir?q=&universo=`, `POST /desk/pedir`; `/research…` → `/desk…` | grava só em `terminal-fila/fila.sqlite` |

As telas novas abrem com quatro blocos: o que mudou, por que importa, o que investigar e lacunas. Esses blocos são calculados a partir do banco do terminal, sem texto gerado por modelo. Todas as telas trazem o aviso de que o conteúdo não é recomendação.

O grafo é um SVG em camadas gerado no servidor, sem JavaScript e dentro da CSP atual. Ao lado do SVG há a mesma cadeia em forma de lista hierárquica, mais legível no celular. Cada relação mostra a situação (sustentada ou hipótese), a confiança com o motivo, a exposição quando foi divulgada e a data de publicação. Os códigos de evidência levam ao trecho literal, com fonte, localizador, datas, SHA-256 e contexto no documento.

## Escrita

O painel não grava em `terminal/terminal.sqlite`: o banco do terminal e os bancos de referência continuam abertos com `mode=ro`, nenhum caminho do painel chama `banco.conectar()`, e um teste confere que os bytes de `terminal.sqlite` não mudam.

A única escrita do Research Desk é `POST /desk/pedir`, que grava apenas na tabela só de acréscimo de `terminal-fila/fila.sqlite` (exceção `ReadWritePaths=-/var/lib/investir/terminal-fila` em `deploy/investir-web.service`). O pedido sai no mesmo formato da CLI e do MCP (`origem="painel"`, `autor` preenchido com o e-mail do Cloudflare Access, `parametros={"universo", "profundidade", "limite": 10}`) e é executado fora do painel pelo trabalhador a cada 5 minutos.

Controles aplicados em `POST /desk/pedir`:
- **Autenticação e CSRF:** passa pelo mesmo controle de `Guarda` em `web/app.py` (JWT do Cloudflare Access + `radar.mesma_origem`; requisições de outra origem recebem `405`).
- **Validação de campos:** `pergunta` entre 3 e 500 caracteres (após normalização de espaços), `universo` em `{br_eua, br, eua}` e `profundidade` em `{triagem, completa}`; valores inválidos devolvem `400` com mensagem amigável.
- **Deduplicação:** se já existir pedido não cancelado com o mesmo `hash` (pergunta normalizada + parâmetros) ainda pendente ou feito nas últimas 24 horas, não grava de novo e redireciona (`303`) informando qual é o pedido existente.
- **Limite diário:** até 10 pedidos por dia vindos do painel (`origem="painel"`), configurável por `INVESTIR_DESK_PEDIDOS_DIA`, contados na própria fila pelo dia civil no fuso local `America/Bahia`. Acima do limite, devolve `429` sem gravar.
- **Fila indisponível:** se `terminal-fila/fila.sqlite` não puder ser criado ou gravado, o painel mostra erro claro (`503`) em vez de `500`. Em `GET /desk`, o painel funciona sem `terminal.sqlite` nem `fila.sqlite` e não cria nenhum dos dois arquivos.

Também continua possível abrir investigações pela voz (`iniciar_investigacao`) ou pela CLI (`investir-terminal investigar`).

## Demonstração

```bash
export INVESTIR_HOME="$(mktemp -d)"
uv run python exemplos/painel/demo.py
INVESTIR_WEB_DEV=1 uv run investir-web     # http://127.0.0.1:8410
```

O script funciona sem rede. Ele importa as três sementes de `exemplos/cadeias`, carrega um universo mínimo com as empresas listadas do grafo e roda duas triagens. O setor vem do SIC ou do setor CVM. Receita e liquidez ficam vazias de propósito.
