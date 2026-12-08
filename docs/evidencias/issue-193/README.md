# Evidências — Issue #193 (M7 · t1: versionamento CVM/SEC, normalização por seções e diff determinístico)

- **Branch:** `agente/193-versionar-documentos-cvm-sec-normalizar`
- **Base de integração:** `origin/mission/192`
- **Commit da implementação e testes:** `d2cd12d`
- **Escopo:** critério 1 do recorte sem modelo da M7 (`#192`) — tabelas aditivas só-acréscimo `documento_versoes` e `documento_secoes`, abertura somente leitura em `pesquisa/banco.py` e `pesquisa/artefatos.py`, normalização estruturada por seções (PDF/HTML/TXT) e motor de diff determinístico (`src/investir/pesquisa/documentos.py`), sem chamadas de modelo nem acesso à rede.
- **Natureza da validação:** testes locais/sintéticos em diretórios temporários (não constitui aceite operacional em produção; deploy segue exclusivamente via atualizador automático quando a missão for integrada).

## Arquivos alterados (escopo verificado)

- `src/investir/pesquisa/banco.py`
- `src/investir/pesquisa/artefatos.py`
- `src/investir/pesquisa/documentos.py` (novo)
- `tests/test_documentos_diff.py` (novo)
- `tests/test_pesquisa.py`

Zero alterações em `deploy/`, `systemd`, `store.py`, `cascade.py` ou credenciais.

## Comandos executados e resultados

| Verificação | Comando | Resultado |
|---|---|---|
| Testes focados (diff + pesquisa) | `uv run pytest -q tests/test_documentos_diff.py tests/test_pesquisa.py` | **123 passed** em 23,70s (offline, sem modelo) |
| Suíte completa (sem privilégio) | `uv run pytest -q` | **1039 passed, 1 skipped**, 1 warning (`StarletteDeprecationWarning` pré-existente em `tests/test_catalisadores.py`) em 239,87s |
| Formatação de diff | `git diff --check origin/mission/192` | **ok** (0 ocorrências) |
| Guarda de segredos/dados locais | `python3 scripts/checar_pr.py --base origin/mission/192` | **ok** (764 arquivos; 0 ocorrências) |
| Prova de reprodutibilidade e controles negativos | Ver [verificacao.json](verificacao.json) | `reprodutivel: true`, `chamadas_modelo: 0`, `modo: "deterministico"`, bloqueios confirmados |

## Controles negativos verificados

1. **Só acréscimo no SQLite:** `UPDATE` e `DELETE` diretos em `documento_versoes` e `documento_secoes` falham com `sqlite3.IntegrityError: só acréscimo`; `INSERT` com `artefato_sha256` ausente ou de provedor divergente falha no trigger `BEFORE INSERT`; tabelas existentes (`artefatos`, `emissores`, `fatos`, `series`, `ingestao_sec_execucoes`) preservadas sem migração destrutiva.
2. **Idempotência e bloqueio de sobrescrita:** registrar o mesmo `(emissor, documento, artefato_sha256)` com metadados críticos idênticos devolve a versão existente sem incrementar `versao`; alterar `publicado_em`, `periodo_inicio`, `periodo_fim`, `periodo_tipo` ou `documento_tipo` levanta `ValueError` sem sobrescrever.
3. **Leitura sem efeito colateral:** `banco.raiz(criar=False)`, `banco.abrir_leitura()` e `artefatos.ler()` em diretórios ausentes ou com permissão `0o555`/`0o444` não criam pastas nem arquivos; arquivo não-SQLite devolve `None`.
4. **Recusas/lacunas explícitas no diff:** emissor diferente (`emissor_incompativel`), granularidade ou duração incompatível (`periodo_incompativel`), ordem cronológica invertida (`periodo_incompativel`), versão inexistente (`versao_inexistente`), artefato ausente ou adulterado no disco (`artefato_invalido`) e teto `max_secoes` registrando `secoes_nao_lidas` com lacuna explícita.
5. **Segurança de parser HTML:** conteúdo e cabeçalhos falsos dentro de `<script>`, `<style>`, `<noscript>`, `<svg>`, `<nav>`, `<footer>`, `<header>` e `<form>` são ignorados; texto externo é tratado apenas como dado.

## Limitações conhecidas e próximo encadeamento

- **Fora do escopo desta parte (t1):** extração de mudanças materiais, validador mecânico de provas e comparação guidance vs realizado (parte t2); exposição via CLI, MCP e ficha web `/empresas/{ticker}` (parte t3); banca cega de três fornecedores e qualquer chamada a modelo pago (fora da missão `#192`).
- **Limitação do parser determinístico:** PDFs exclusivamente em imagem (escaneados sem camada de texto) não produzem texto via `pypdf` e resultam em seção vazia sem OCR; cabeçalhos não padronizados em texto corrido sem marcação estrutural caem no fallback `documento-completo`.
