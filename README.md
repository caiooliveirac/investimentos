# Investir

Sistema pessoal de inteligência financeira multiagente. Somente leitura no mundo financeiro: propõe, nunca executa. Escritas locais explícitas e auditáveis não são ordens, pagamentos ou transferências.

## Uso rápido (Mac)

```bash
uv sync
mkdir -p ~/.investir
cp exemplos/estado.exemplo.json ~/.investir/estado.json      # edite com seus dados
cp exemplos/politica.exemplo.json ~/.investir/politica.json  # pesos do núcleo
uv run pytest
```

### Conectar ao Claude Desktop

Em `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "investir": {
      "command": "uv",
      "args": ["--directory", "/caminho/para/investir", "run", "investir-mcp"]
    }
  }
}
```

Depois peça: "rode o ritual diário do Investir".

Veja [SPEC.md](SPEC.md) para o contrato do produto, memória e critérios de aceitação,
[AGENTS.md](AGENTS.md) para as regras de trabalho e [DECISIONS.md](DECISIONS.md)
para decisões versionadas, justificativas e esperas.

## Painel web (leitura financeira; escritas locais limitadas)

`investir-web` serve um painel em `127.0.0.1:8410`: proposta da cascata, juros e inflação,
reserva, dívidas e a linha do tempo da memória. GET/HEAD para consulta; a memória
e o banco do terminal são somente leitura no painel. Não consulta fontes de mercado
durante a leitura (o BCB é consultado pelo ritual).

Rotas vigentes na base da M3:

- Hoje (`/`), Meus dados (`/dados`), Política (`/politica`), Memória (`/memoria`),
  Mercado (`/mercado`, `/ativo/{ticker}`), APIs de leitura `/api/resumo` e `/api/serie/{ticker}`.
- Radar (`/radar`, `/radar/ideia/{id}`); oficina (`/teses`, `/teses/{id}`, `/teses/{id}/editar`).
- Explorador (`/explorador`, `/explorador/tema/{slug}`, `/explorador/no/{no_id}`,
  `/explorador/relacao/{id}`, `/evidencia/{id}`), Research Desk
  (`/desk`, `/desk/descobrir`, `/desk/{id}`), empresas (`/empresas`, `/empresas/{ticker}`).
  `/research` e `/patrimonio` redirecionam; `/catalisadores` e `/laboratorio` são áreas
  anunciadas na base desta missão. `/sw.js` serve o service worker; saúde abaixo.
- POSTs permitidos apenas nas rotas explícitas, com autenticação e mesma origem:
  `/dados` (entrada local), `/radar/{id}/triagem`, `/teses/nova`,
  `/teses/{id}/salvar`, `/teses/{id}/comentar`, `/teses/{id}/registrar` (pedido ao
  trabalhador) e `/desk/pedir` (fila do terminal). Nada opera no mercado.

Em produção fica atrás do Cloudflare Tunnel (sem porta aberta no servidor) e do Cloudflare
Access (login por código no e-mail, só o dono). O painel também confere o JWT do Access em
toda requisição, exceto os sinais públicos de vida e prontidão (`/saude` e `/saude/pronto`),
e não sobe sem `INVESTIR_ACCESS_TEAM`, `INVESTIR_ACCESS_AUD` e
`INVESTIR_ACCESS_EMAILS` (ver `deploy/investir-web.service`).

Local: `INVESTIR_WEB_DEV=1 uv run investir-web` e abra http://127.0.0.1:8410.

## Saúde operacional, integridade da memória e snapshots

- `GET /saude` é público e responde exclusivamente `ok` (200): o processo web está vivo, não consulta nenhum banco e não comprova frescor.
- `GET /saude/pronto` é público e responde exclusivamente `pronto` (200) ou `não pronto` (503): sonda local somente leitura da memória (vazia ou íntegra) e das tabelas essenciais das bases, sem detalhes, contagens, hashes, caminhos nem inicialização de arquivos (não equivale a frescor).
- `GET /saude/detalhe` (link no rodapé e no aviso do Hoje) e `GET /api/saude` (JSON)
  exigem a mesma autenticação das outras telas. São somente leitura; não inicializam bases
  e não exibem valores pessoais, tickers da carteira, perguntas da fila ou segredos.
- **Estados da memória** (exibidos no cabeçalho/rodapé, em `/memoria`, `/api/resumo` e `memoria.estado` em `/api/saude`):
  `ausente` (*Memória ausente*), `vazia` (*Memória vazia*), `integra` (*Memória íntegra*),
  `adulterada` (*Memória adulterada*) e `ilegivel` (*Memória ilegível*). Somente `integra`
  (cadeia não vazia verificada) recebe selo positivo; em `adulterada` ou `ilegivel`, proposta,
  histórico e dados dependentes da memória não são apresentados como confiáveis.
- **Snapshots e restauração:** `investir-copia` (`snapshot --origem <dir> --destino <dir> [--reter N]`,
  `verificar --snapshot <dir>` ou `--origem <dir> [--referencia <dir>]`, e
  `restaurar --snapshot <dir> --destino <dir> --offline [--somente-invalidos] [--permitir-perda-eventos]`)
  gera cópias SQLite verificáveis fora da pasta de dados e protege a memória contra perda de
  eventos mais novos; é acionado automaticamente por `deploy/investir-atualizar.sh` (sem
  `--permitir-perda-eventos`).
- **Em dia** (`ok`): sucesso comprovado dentro do prazo da rotina; **atrasado**: precisa de atualização;
  **parcial**: só parte da rodada ficou válida; **falhou**: tentativa ou leitura sem sucesso;
  **desabilitado**: fonte não habilitada; **sem dados**: ainda não há sucesso comprovado;
  **base ausente**: arquivo necessário não existe; **em andamento**: tentativa ainda sem conclusão.
  Última tentativa e último sucesso são distintos; falhas e parciais não renovam sucesso.
- Ritual diário (e ao salvar Meus dados), mercado/notas por pregão, Radar por fonte (13F
  trimestral, CDA/histórico mensais), pesquisa semanal e trabalhador da fila a cada 5 minutos.
  A carga diária do terminal (universo BR/EUA, SIC e sementes) e a checagem diária de falsificadores
  são instaladas automaticamente pelo deploy. O Research Desk exibe a cobertura datada, as origens e
  as últimas etapas, inclusive falta de contato SEC. Veja a [política de carga](docs/terminal-research/investigacoes.md#carga-automática-do-universo-e-das-cadeias-90).
  Veja o [contrato de saúde](docs/saude-operacional.md) para datas, tolerâncias e saídas da CLI.

## Radar (feed de ideias)

`investir-radar` junta ideias de fontes grátis em `$INVESTIR_HOME/radar/radar.sqlite`: carteiras mensais
de gestoras (CVM CDA), 13F de investidores americanos (SEC), cartas e memos (RSS ou páginas), fatos
relevantes e negociação de administradores (lidos do `mercado.sqlite`), anomalias de preço e volume, e
discussões abertas (busca pública da Bluesky e RSS de canais do YouTube) sobre os papéis das suas teses.
X e Reddit ficam de fora: API do X paga; RSS e API pública do Reddit encerrados (nov/2026 a mar/2027).
A tela `/radar` do painel mostra os cartões com sinal, advogado do diabo e as teses ligadas; os botões
de triagem gravam só no `radar.sqlite`. Pelo Claude: `radar_feed`, `radar_ideia`, `radar_promover`,
`radar_vincular`, `radar_registrar` (tweets e artigos colados à mão), `radar_triar`.

Fontes padrão em `src/investir/radar/padrao.json`; para mudar, copie para `$INVESTIR_HOME/radar.json`.
Todo acesso ao vivo à SEC (13F, pesquisa, universo EUA/SIC e documentos) exige
`INVESTIR_SEC_UA` com identificação e e-mail de contato real, configurado privadamente pelo operador
(`/etc/investir/radar.env` nas rotinas que o leem). A antiga chave `sec_user_agent` em radar.json
não é mais aceita; não coloque o contato em arquivos do repositório.
O Radar padrão inclui **Gestores · SEC 13F**, sem deduzir ticker de CUSIP; compare as datas de entrega
e a última tentativa de cada gestor. Emendas 13F-HR/A não entram na comparação.
No servidor, a implantação e convergência das units e diretórios é feita pelo
[atualizador automático](deploy/investir-atualizar.sh), após teste em sandbox e
snapshot; a conferência operacional permanece com o operador.
Roadmap de fronteira: [prioridades](docs/roadmap.md) e [missões prontas](docs/missoes-propostas.md).

## Inteligência de gestoras

O painel tem cobertura em `/gestoras`, ranking por mandato em `/gestoras/ranking` e calendário em
`/catalisadores`. Os três leem dados coletados em segundo plano. Para consultar pelo terminal:

```bash
uv run investir-gestoras cobertura metricas --dias 30
uv run investir-gestoras cobertura relatorio --saida ./cobertura
```

Veja o [roteiro de execução, backup e migração](docs/missoes/issue-38/t7.md) e a
[cobertura observada na missão](docs/evidencias/issue-38/cobertura.md).

## Governança e fontes

Antes de contribuir, leia [AGENTS.md](AGENTS.md). O check local
`python3 scripts/checar_pr.py --base origin/main` verifica segredos/dados locais
e espaços; nos PRs, confira os checks hospedados e o SHA na página do PR. A CI
versionada aguarda autorização para alterações de workflow; sem check
equivalente do orquestrador, esse aceite segue pendente. Para partes orquestradas,
use a ref de integração como base. O [registro de decisões](DECISIONS.md)
distingue aceite em fixture de aceite operacional.

A [avaliação de termos](docs/governanca/termos-de-fontes.md) explica as fontes
desativadas por padrão. As notas dependentes de fundamentos não são renovadas
quando a fonte está indisponível, mesmo que haja cache.
