# Evidências — Issue #232 (Missão #201 · `r3r3_req2`)

Correção dos dois defeitos de lógica de REQ-2 no motor de catalisadores (`src/investir/gestoras/catalisadores/`):
1. **Defeito 2(a):** verificação de pertencimento do dia expresso ao evento confirmado (tipo/subtipo, período de referência, cláusula em documento multi-evento, exclusão de metadados de protocolo IPE, data de publicação e data anterior/substituída, e conferência de emissor).
2. **Defeito 2(b):** precedência de reconvocação oficial mais recente sobre cancelamento antigo com a mesma data e ordenação por data/hora de publicação normalizada em UTC com migração SQLite estritamente aditiva (`publicado_em_ts`).

## Referências Git

- Base de integração (`origin/mission/201`): `a2422565c38d364d3e918b32c6fbfec7635d3448`
- Branch de trabalho: `agente/232-corrigir-prova-do-dia-por-evento-e-prece`
- Commit de código e testes: `3dc170865512471a1909931dbb4cafa9106b237b`

## Arquivos alterados

- `src/investir/gestoras/catalisadores/modelo.py`
- `src/investir/gestoras/catalisadores/banco.py`
- `src/investir/gestoras/catalisadores/fontes.py`
- `tests/test_catalisadores.py`

## Comandos executados e resultados

### 1. Suíte focada (critério de aceite da issue)

```bash
uv run pytest -q tests/test_catalisadores.py tests/test_revisao_issue_38.py tests/test_gestoras_fontes.py
```

Resultado:
- `86 passed, 1 warning in 32.57s` (exit code `0`)

### 2. Suíte completa do repositório (usuário sem privilégio, sem rede real)

```bash
uv run pytest -q
```

Resultado:
- `1096 passed, 1 skipped, 1 warning in 245.74s (0:04:05)` (exit code `0`)

### 3. Checagem de diff e segredos/dados locais

```bash
git diff --check
python3 scripts/checar_pr.py --base origin/mission/201
```

Resultado:
- `git diff --check: ok`
- `Segredos/dados locais: 809 arquivos; 0 ocorrências.` (exit code `0`)

## Controles negativos e regressões cobertas

Todos verificados offline com fixtures artificiais e HTTP simulado (`httpx.MockTransport`) em `tests/test_catalisadores.py`:

1. **Pertencimento do dia ao evento confirmado (`test_prova_do_dia_recusa_outro_evento_mesmo_emissor_metadado_ipe_data_anterior_e_outro_emissor`):**
   - Recusa na gravação (`registrar` e `registrar_revisao`) quando a data no trecho pertence a outro evento do mesmo emissor: AGO, AGE, pagamento de dividendos, teleconferência ou trimestre diferente (`2T26` vs `3T26`).
   - Recusa quando documento multi-evento (`AGO em 10/11/2026. Divulgacao de Resultados 3T26 em 18/11/2026.` e frase coordenada `Teleconferencia ... em 10/11/2026 e Divulgacao ... em 18/11/2026`) troca as datas; aceita cada evento com sua própria data.
   - Recusa quando o dia aparece apenas em metadados de protocolo IPE (`Data_Referencia=`, `Data_Entrega=`), em data anterior/substituída (`de 10/11/2026 para 17/11/2026`, `anteriormente prevista para 10/11/2026`) ou em data de publicação (`Em 10/11/2026 a Companhia informa que divulgara... em 17/11/2026`).
   - Recusa quando a evidência referencia outro emissor por ticker B3 (`RENT3`), código CVM no localizador (`cvm:19739`), razão social cadastrada em `nos` (`LOCALIZA RENT A CAR S.A.`) ou CIK SEC distinto (`0000789019` vs `0001045810`).
   - Na leitura de registro legado pré-existente com evidência de outro evento (antes e após a data do evento): marca `confirmacao_sem_prova=True`, `status_exibicao='Sem prova da data'`, `vencido_sem_confirmacao=False`, exclui de `proximos_eventos["eventos"]` e de `vencidos_sem_confirmacao`, e emite lacuna `confirmacao_sem_prova`.

2. **Extração multi-evento e extrato IPE limpo (`test_extracao_multi_evento_m7_e_extrato_ipe_limpo`):**
   - `coletar_documentos_m7` segmenta múltiplos eventos na mesma linha (por sentença e por coordenação) atribuindo a cada evento apenas o trecho específico do seu próprio dia, todos com `trecho_conferido=True` e SHA-256 conferido.
   - `coletar_ipe` gera evidência de calendário sem `Data_Referencia=` e sem `Data_Entrega=` no trecho conferido (mantendo o extrato completo no artefato).

3. **Reconvocação oficial mais recente com a mesma data e ordenação por data/hora UTC (`test_reconvocacao_oficial_mesma_data_dia_posterior_mesmo_dia_fusos_e_historico`):**
   - Reconvocação em dia posterior para a mesma data e mesmo `ref`: cria novo membro com `#rev:` determinístico, copia vínculos autorizados, preserva membro cancelado (`Invalidado`) e registro `cancelamento` em `gc_revisoes`, bloqueia versão antiga anterior ao cancelamento (`versao_anterior_cancelada`) e é idempotente sob repetição.
   - Cancelamento e reconvocação no mesmo dia com horários e fusos distintos (`-03:00`, `-05:00`, `Z`): normalização UTC garante precedência correta (`09:30-05:00` = `14:30Z` vence `11:00-03:00` = `14:00Z`), preserva `offset_origem`, converte corte do painel para `America/Bahia`, mantém atraso (`Vencido, sem confirmação`) após a data e dedupe sob repetição.
   - Fluxo ponta a ponta em `coletar_ipe` com `Data_Entrega` contendo hora no mesmo dia (`09:00:00` → cancelamento `11:00:00` → reconvocação `15:00:00`).

4. **Compatibilidade de banco antigo `?mode=ro` e migração aditiva (`test_compatibilidade_banco_antigo_sem_coluna_publicado_em_ts_ro_e_migracao_aditiva`):**
   - Leitura `?mode=ro` em banco com schema anterior (`gc_metadados` e `gc_revisoes` sem `publicado_em_ts`) funciona sem erro retornando `publicado_em_ts=None`.
   - `preparar(c)` em escrita executa `ALTER TABLE ... ADD COLUMN publicado_em_ts TEXT` de forma idempotente, preservando dados antigos e triggers só-acréscimo (`BEFORE UPDATE`/`BEFORE DELETE`).

## Limitações e aceite operacional

- Ambiente local descartável com fixtures artificiais e HTTP simulado; não substitui aceite operacional na VPS (que **aguarda operador** após integração na `main` via atualizador automático).
- Sem chamadas de rede real, sem serviços/modelos pagos, sem acesso a produção ou credenciais.
