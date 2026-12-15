# Issue #247 (cor2x, tentativa 2/3) — correções do gate de aceite da missão #201

Correções de runtime dos achados objetivos da revisão integrada, com teste de
regressão por achado. Nenhum navegador foi aberto; o julgamento visual das telas
(`/catalisadores` e `/radar`) é do dono.

## REQ-1 — piloto setorial (B1 período incompatível, B2 lacuna por indicador)

| Achado | Correção | Prova |
| --- | --- | --- |
| Faixa de 364–371 dias como prova de exercício anual; deslocamento em um ano com dia bissexto descoberto; exceção de semanas para qualquer par adjacente | `src/investir/pesquisa/setorial.py`: exercício anual só com 12 meses civis exatos (fim na véspera do aniversário do início) ou 52/53 semanas exatas (364/371 dias); par comparável do mesmo calendário, encostado sem lacuna nem sobreposição; `periodo.calendario` expõe o tipo e o Desk rotula 52/53 semanas como semanas, não como 12 meses | `tests/test_pesquisa.py`: `test_piloto_recusa_par_deslocado_com_dia_bissexto_descoberto`, `test_piloto_recusa_duracao_intermediaria_adjacente` (367/370 dias e início em 02/01), `test_piloto_recusa_par_misto_meses_civis_e_semanas`; teste pré-existente de 52/53 semanas segue verde |
| Sem `pesquisa.sqlite`, lacuna coletiva em vez de lacuna por KPI | `src/investir/terminal/agentes.py`: removido o atalho `cp is None`; o agente passa por `setorial.avaliar`, que devolve uma lacuna `cobertura insuficiente` por indicador | `tests/test_terminal_descoberta.py::test_piloto_sem_pesquisa_sqlite_gera_lacuna_por_indicador` |

## REQ-2 — ordem de chegada retirava reconvocação válida

Sonda de permutações (6 ordens de convocação 01/10, cancelamento 10/10 e
reconvocação 20/10, mesma data e mesma `ref`, bancos descartáveis): antes da
correção, a ordem convocação → reconvocação → cancelamento terminava sem nenhum
próximo evento — a idempotência exata absorvia a reconvocação sem registrar sua
publicação e o cancelamento antigo, ao chegar por último, invalidava o membro.

| Correção | Prova |
| --- | --- |
| `src/investir/gestoras/catalisadores/banco.py`: documento novo da mesma data em membro existente vira revisão `comprovacao_adicional`; a precedência do membro (`_ordem_membro`) usa a publicação efetiva (metadados ou comprovação mais recente) no cancelamento, no dedupe e na remarcação; o retorno do cancelamento informa o `vigente_id` que restou | `tests/test_catalisadores.py::test_reconvocacao_sobrevive_a_qualquer_ordem_de_chegada_dos_documentos` (6 ordens, versão antiga por último, repetição do cancelamento sem efeito) |

## REQ-3 — emissor trocado por ticker e tese de outro emissor

| Achado | Correção | Prova |
| --- | --- | --- |
| Agenda trocava o emissor quando um ticker identifica duas empresas | `src/investir/web/catalisadores.py`: `_indice_empresas` guarda um registro por emissor por ticker e `_sujeito_html` só linka com a ficha do sujeito do evento; ticker ambíguo sem sujeito de empresa fica sem link | `tests/test_web.py::test_catalisadores_ticker_duplicado_nao_troca_emissor_nem_sustenta_tese_alheia` |
| Detalhe renderizava tese da Oficina de outro emissor (vínculo por ticker com emissor explícito incompatível) | `src/investir/gestoras/catalisadores/fontes.py`: tese com emissor explícito não gera chave `tk:` e ticker ambíguo não resolve sujeito; `src/investir/web/catalisadores.py`: `_sustentados` devolve emissor/ticker de cada tese e `_alvo_html` exige compatibilidade com o evento (vale também para vínculo já gravado e para `gt:`) | `tests/test_catalisadores.py::test_vinculo_com_emissor_explicito_nao_vaza_pelo_ticker_para_outro_emissor` e o teste web acima |
| `radar.py`: import de `hoje_painel` fora do try, comparação lexicográfica de datas e falta de teste da virada de fuso | `src/investir/web/radar.py`: imports dentro do try de `_ponte()`, datas validadas com `date.fromisoformat` e comparadas como datas | `tests/test_web.py::test_radar_ponte_prazo_de_hoje_bahia_visivel_com_servidor_em_utc` (GET `/radar` às 23h30 Bahia/02h30 UTC) |

## REQ-4 — piloto BR/EUA ponta a ponta reproduzido nesta rodada

`reproduzir_req4.py` (neste diretório) executa o fluxo inteiro em ambiente
descartável, com fixtures artificiais e as referências públicas oficiais do piloto
(CVM DFP e SEC companyfacts, sem download), e falha com código nonzero se qualquer
conferência quebrar. Saída integral em `req4-piloto.txt`:

```
uv run python docs/evidencias/issue-247/reproduzir_req4.py
```

| Etapa | Resultado observado |
| --- | --- |
| Processamento setorial BR/EUA | SOFT3 (CVM DFP) e SFTW (SEC 10-K) artificiais: crescimento 0,1000 e margem 0,6000, com fórmula, unidade `percentual`, período 2025-01-01 a 2025-12-31 (`meses_civis`) contra 2024, documento, `entradas_sha` e validade até 2027-09-19 |
| Confirmado com documento, hash e data | AGO 2027 em 2027-04-28 (CVM IPE, SHA-256 `8665c97e…e9ad7`) e 10-K 2027 em 2027-08-15 (SEC EDGAR, SHA-256 `a4cf7588…eec1`), ambos `confirmacao_sem_prova=False` |
| Inferido com regra | Janela legal de entrega ITR 2026-10-01 a 2026-11-12, regra `prazo_regulatorio:cvm_80_art31_45d`, estado `inferido` |
| Prazo de falsificador com vínculo | Premissa da tese da Oficina: checar até 2027-02-15, regra `checar_ate:oficina:1:v1:p1`, vínculo `oficina:1` (mais revisão e invalidação projetadas por `fontes.da_oficina`) |
| CLI | `investir-gestoras catalisadores proximos --hoje 2026-10-25 --horizonte 365`: `situacao=ok`, 6 próximos com os quatro ids |
| Rota | GET `/catalisadores` e detalhes: 200, `Confirmado` × `Inferido`, `28 abr 2027`, `CVM IPE`, `SEC EDGAR`, SHA-256 visível, links `/empresas/WEGE3` e `/teses/1` |
| Briefing | `resumo_para_voz` com eventos `Confirmado` e `Inferido` (estado, data, fonte, sujeito), fala de 335 caracteres terminando em «Não é recomendação.» |

**Pré-requisito pendente:** na mesma reprodução, `estudo.adocao_catalisadores()`
devolve `adotado=False` («A oficina não tem versão vigente com registro efetivado
e vínculo ou prazo verificável. Rascunho não conta como acompanhamento.»). Sem tese
real em acompanhamento registrada na memória íntegra, o piloto permanece fora do
menu, por desenho.

**Aguarda operador:** o aceite operacional pós-integração (SHA e alvo do
atualizador, units e permissões, `/saude`, `/saude/pronto`, saúde autenticada,
integridade da memória e snapshots) não foi executado nesta reprodução local;
nenhuma produção é declarada verde.

## Comandos

Ver `req1-pytest.txt`, `req2-req3-pytest.txt`, `req4-piloto.txt`,
`pytest-completo.txt` e `checagens.txt` neste diretório. Controle negativo: cada teste novo falha contra o
código anterior pelo defeito correspondente (a sonda de permutações do REQ-2 foi
executada antes da correção e reproduziu a perda da reconvocação numa das seis
ordens).
