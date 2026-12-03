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
