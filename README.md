# Investir

Sistema pessoal de inteligência financeira multiagente. Somente leitura: propõe, nunca executa.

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

Veja `SPEC.md` para regras, memória e critérios de aceitação.

## Painel web (somente leitura)

`investir-web` serve um painel em `127.0.0.1:8410`: proposta da cascata, juros e inflação,
reserva, dívidas e a linha do tempo da memória. Só aceita GET, abre o banco em modo somente
leitura e não faz chamadas de rede (o BCB é consultado só pelo ritual).

Em produção fica atrás do Cloudflare Tunnel (sem porta aberta no servidor) e do Cloudflare
Access (login por código no e-mail, só o dono). O painel também confere o JWT do Access em
toda requisição e não sobe sem `INVESTIR_ACCESS_TEAM`, `INVESTIR_ACCESS_AUD` e
`INVESTIR_ACCESS_EMAILS` (ver `deploy/investir-web.service`).

Local: `INVESTIR_WEB_DEV=1 uv run investir-web` e abra http://127.0.0.1:8410.
