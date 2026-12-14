# Evidências · Issue #203 (Missão #201 · t2) — Evolução do calendário de catalisadores com prova e histórico

- **Branch:** `agente/203-evolua-o-calendario-existente-com-prova`
- **Base de integração:** `mission/201` (`06ef70c`, incluindo t1/#204)
- **Escopo:** evolução determinística (sem modelo pago, sem alterar units/permissões, somente leitura na consulta) de `src/investir/gestoras/catalisadores/` (`modelo.py`, `banco.py`, `fontes.py`, `comandos.py`, `__init__.py`) e cobertura de testes em `tests/test_catalisadores.py`.

## Contrato compartilhável entregue para t3 (`/catalisadores` e `resumo_para_voz`)

### Assinaturas públicas exportadas por `investir.gestoras.catalisadores`

1. **Consulta somente leitura compartilhável (`banco.proximos_eventos`):**
   ```python
   proximos_eventos(
       c: sqlite3.Connection | None,
       *,
       agora_ref: datetime | None = None,
       hoje: date | None = None,
       horizonte_dias: int = 180,
       sujeitos: Sequence[str] | None = None,
       alvos: Sequence[str] | None = None,
       incluir_vencidos: bool = True,
       incluir_macro: bool = True,
       limite: int | None = None,
   ) -> dict[str, Any]
   ```
   - `situacao`: `"banco_ausente" | "tabelas_ausentes" | "sem_dados" | "sem_prova" | "sem_eventos_futuros" | "ok" | "parcial"`
   - `tem_dados`, `tem_prova_faltante`, `tem_eventos_futuros`: booleanos explícitos para t3 distinguir ausência de dados, falta de prova e ausência de eventos futuros.
   - `referencia`: `{"hoje_painel", "fuso_painel": "America/Bahia", "agora_painel", "de", "ate"}`
   - `eventos`: eventos futuros abertos (`confirmado` ou `inferido`), omitindo substituídos, retirados, cancelados (`invalidado`) e ocorridos (`ocorrido`), com:
     - `status_exibicao` (`"Confirmado"`, `"Inferido"`, `"Vencido, sem confirmação"`, `"Ocorrido"`, `"Invalidado"`, `"Substituído"`, `"Retirado"`)
     - `comprovado` (`bool`), `evidencia_resumo` (`id`, `fonte`, `url`, `localizador`, `publicado_em`, `as_of`, `conteudo_sha256`, `trecho`, `trecho_conferido`, `documento_versao_id`)
     - `tipo_temporal` (`"data_civil"` | `"instante"`), `data_fonte_inicio`, `data_fonte_fim`, `data_painel_inicio`, `data_painel_fim`, `instante_origem`, `offset_origem`, `instante_painel`
     - `evento_chave`, `versao_fonte`, `vinculos`, `tem_vinculo`
   - `vencidos_sem_confirmacao`: eventos abertos vencidos sem nova prova (`estado` preservado, `status_exibicao == "Vencido, sem confirmação"`).
   - `lacunas`: lacunas abertas das últimas rodadas por fonte (`fonte`, `tipo`, `codigo`, `sujeito`, `mensagem`, `rodada_id`, `registrada_em`).
   - `ultima_rodada` e `contadores`.

2. **Detalhe com histórico completo (`banco.detalhe`):**
   ```python
   detalhe(
       c: sqlite3.Connection,
       catalisador_id: str,
       *,
       hoje: date | None = None,
       agora_ref: datetime | None = None,
   ) -> dict[str, Any] | None
   ```
   - Acrescenta `historico_revisoes`, `substitui_anteriores`, `evidencia_resumo`, `comprovado`, `retirado` e campos temporais preservando todos os campos legados.

3. **Projeção e revisão de fontes (`fontes` e `banco`):**
   - `fontes.da_oficina(c, c_oficina, *, cp=None, cm=None, autor=...)`
   - `fontes.coletar_documentos_m7(c, cp, *, sujeitos=None, c_oficina=None, cm=None, hoje=None, agora_ref=None, provedores=("cvm", "sec"))`
   - `fontes.vinculos_autorizados(c, *, cp=None, cm=None, c_oficina=None)`
   - `banco.registrar_revisao(...)`, `banco.registrar_rodada(...)`, `banco.ultimas_rodadas(c)`
   - `modelo.hoje_painel(agora_ref=None)`, `modelo.agora_painel(agora_ref=None)`, `modelo.parse_instante_iso(valor)`, `modelo.parse_instante_texto(texto)`, `modelo.chave_evento_estavel(...)`, `modelo.detectar_sinal_revisao(texto)`

4. **CLI (`investir-gestoras catalisadores`):**
   - `coletar [--ano AAAA] [--hoje AAAA-MM-DD] [--ipe] [--documentos-ipe] [--emissor-ipe ...] [--sec] [--falsificadores] [--oficina] [--macro]`
   - `reconciliar [--hoje AAAA-MM-DD]`
   - `proximos [--hoje AAAA-MM-DD] [--horizonte 180] [--sujeito ...] [--alvo ...] [--sem-vencidos] [--sem-macro] [--limite N]`
   - `listar`, `ver`, `anexar` (agora aceitando `--origem ri|setorial|sec|ipe`, `--instante-origem`, `--evento-chave`, `--sinal`, `--versao-fonte`), `estado`.

## Tabelas aditivas (100% só-acréscimo)

Adicionadas em `terminal.sqlite` com triggers `BEFORE UPDATE` e `BEFORE DELETE` (`RAISE(ABORT, 'só acréscimo')`) e toleradas como ausentes em bancos antigos abertos com `?mode=ro`:
- `gc_metadados`: identidade estável (`evento_chave`), separação `data_civil` vs `instante` com `offset_origem` e `data_painel_*` (`America/Bahia`), `versao_fonte`, `documento_versao_id`.
- `gc_revisoes`: trilha só-acréscimo de remarcações, chegadas fora de ordem (`revisao_anterior`), cancelamentos, comprovações adicionais e alteração/retirada/reativação de prazos da Oficina.
- `gc_rodadas`: histórico de rodadas por fonte (`ok`, `parcial`, `indisponivel`, `sem_escopo`, `bloqueada`) e lacunas estruturadas.

## Referências oficiais públicas (sanitizadas)

- **CVM Dados Abertos (IPE, ODbL):** `https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/IPE/DADOS/ipe_cia_aberta_2026.zip` e `https://www.rad.cvm.gov.br/ENET/frmDownloadDocumento.aspx?NumeroProtocoloEntrega=...` (host permitido em `terminal.evidencia.HOSTS["cvm"]`; download de documento oficial só sob autorização explícita `--documentos-ipe` ou via cache/versões M7).
- **SEC EDGAR (Fair Access, guarda central `INVESTIR_SEC_UA`):** `https://data.sec.gov/submissions/CIK0001045810.json` e documentos versionados da M7 em `https://www.sec.gov/Archives/edgar/data/...`.
- **Resolução CVM nº 80/2022 (arts. 30 e 31)** e **SEC 17 CFR 240.12b-2 / Forms 10-K, 10-Q, 20-F** para prazos regulatórios inferidos.

## Smoke offline em sandbox descartável (BR + EUA + Oficina + Falsificador)

Execução determinística com fixtures artificiais e HTTP simulado (`hoje_painel = 2026-10-01`, `America/Bahia`):
- `situacao`: `"ok"`
- `contadores`: `futuros=7`, `confirmados=2` (1 CVM IPE `WEGE3` com SHA-256 `77dba397ccfd...`, 1 SEC 8-K M7 `NVDA` com SHA-256 `e1528635c6c5...` e virada de fuso `2026-11-12T22:30:00-05:00` → `data_fonte=2026-11-12`, `data_painel=2026-11-13`), `inferidos=5` (2 janelas regulatórias CVM/SEC + 1 falsificador `checar_ate` + 2 prazos da Oficina `revisar_em` e `invalidacao`), `ocorridos_total=7` (omitidos de `eventos` futuros), `com_vinculo=5`, `sem_vinculo=2` (`NVDA` sem tese na Oficina permanece sem vínculo artificial).

## Comandos e resultados de verificação

- `uv run pytest -q tests/test_catalisadores.py tests/test_catalisadores_macro.py` → `22 passed, 1 warning in 16.09s` (100% offline, sem rede real).
- `uv run pytest -q tests/test_gestoras_fontes.py tests/test_catalisadores.py tests/test_catalisadores_macro.py` → `65 passed, 1 warning in 23.63s` (pós-merge com `mission/201`).
- `uv run pytest -q` (suíte completa pós-merge com `mission/201` / #204) → `1073 passed, 1 skipped, 1 warning in 251.80s`.
  - Na resolução de conflito com `mission/201` (`06ef70c`), foi consolidado o ajuste da data `<pubDate>` em `tests/test_gestoras_fontes.py::test_noticia_nao_vira_carta_cota_semanal_e_radar_leads` (preservando o comentário explicativo da t1/#204 e a geração determinística com `format_datetime(..., usegmt=True)` relativa a `datetime.now(UTC) - timedelta(days=1)`), deixando 100% da suíte verde sem relaxar nenhuma guarda.
- `git diff --check` e `git diff --check missao/base...HEAD` → `ok` (exit 0).
- `python3 scripts/checar_pr.py --base missao/base` → `781 arquivos; 0 ocorrências` (exit 0).

## Limitações e aceite operacional

- Todas as provas acima são **aceite local em sandbox descartável com fixtures artificiais e HTTP simulado** — não equivalem a aceite operacional em produção (aguarda integração, t3/t4 e confirmação do operador na VPS).
- O download de documentos `Link_Download` do IPE (`www.rad.cvm.gov.br`) permanece desligado por padrão na coleta (`--documentos-ipe` opcional), privilegiando o uso determinístico de artefatos/versões M7 já ingeridos e evitando sobrecarga de requisições no ENET.
