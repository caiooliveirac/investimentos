# Evidências da issue #79 (M1 / #70 t5 — revisão adversarial e demonstração)

Demonstração integrada e comparação visual das telas da M1 após as correções cirúrgicas da revisão adversarial. Todo o fluxo roda em um `INVESTIR_HOME` temporário, em loopback local (`127.0.0.1`), com BCB falso, bancos SQLite descartáveis e dados inteiramente artificiais — sem acesso à produção, sem patrimônio real, sem credenciais e sem rede externa.

Reprodução (Chromium headless local, sem GPU / renderização por software):

```bash
uv run python docs/evidencias/issue-79/demonstrar_m1.py
```

## Capturas integradas (1366 px, < 300 KB cada)

Cópias idênticas estão em [`../issue-70/demonstracao/`](../issue-70/demonstracao/).

| Tela | Arquivo | O que comprova |
| --- | --- | --- |
| Hoje (`/`) | [hoje.png](hoje.png) | Proposta atual após preencher Meus dados + ritual com BCB falso; Satélite (`FICT3`, R$ 300,00) + Núcleo (`renda fixa via Título de exemplo`, R$ 700,00) = R$ 1.000,00; degraus `1b Reserva inicial` e `2 Reserva-alvo` separados; aviso amarelo de saúde operacional e link no rodapé |
| Saúde operacional (`/saude/detalhe`) | [saude.png](saude.png) | 6 rotinas + fontes do Radar com tentativa × sucesso separados; `2 rotinas pedem atenção`; `Mercado · notas` parcial (`4 atuais · 1 antiga · 2 sem nota.`); `Radar` parcial com `Feed 1` falhou, `Feed 2` em dia, `Histórico de gestoras` falhou após sucesso antigo, `13F`/`X` desabilitados; sem e-mail, valores ou nomes livres de feeds |
| Mercado (`/mercado?liq=0`) | [mercado.png](mercado.png) | Notas frescas de `2026-12-04` (`FICT3` 82, `BANC4` 8), nota antiga (`VELH3` 11, `2026-12-03 · antiga`, cor neutra), ilíquido (`ILIQ3`) e sem base (`SEM3`, `sem cotações`), chip `Liquidez: Qualquer ×` preservado na ordenação e aviso com acentuação correta (`pontuação`) |
| Radar (`/radar`) | [radar.png](radar.png) | Bloco `Fontes` com tentativa × sucesso distintos, `Antigo` em feeds/histórico, nomes das variáveis faltantes (`INVESTIR_SEC_UA`, `INVESTIR_X_BEARER`) sem valores, e pauta `FICT3` (`Sua tese`, sinal 100, 2 fontes convergentes, nota 82/100 e advogado do diabo) localizada no topo |

## Comparação com as capturas das partes anteriores

Foram inspecionadas todas as capturas das partes t1–t4 (`issue-70/hoje/*.png`, `issue-72/mercado-fixture.png`, `issue-70/radar/fontes.png`, `issue-73/fontes-mobile.png`, `issue-70/saude/*.png`) contra as capturas integradas desta revisão:

1. **Chip ausente e perda de `liq=0` em Mercado (`issue-72/mercado-fixture.png`) — corrigido:** na captura de t2, o seletor `Liquidez mínima/dia` estava em `Qualquer` (`liq=0`), mas não havia chip `Liquidez: Qualquer ×` e clicar em qualquer coluna de ordenação apagava `liq=0` por causa de `0 in (None, "", False)` em `_qs()`. Na nova [mercado.png](mercado.png), o chip aparece e a ordenação preserva `liq=0`.
2. **Identificador técnico sem acento no aviso de Mercado (`issue-72/mercado-fixture.png`) — corrigido:** a captura anterior exibia `"Coleta ou pontuação incompleta em: pontuacao."`. Agora exibe rótulos legíveis em português (`pontuação`, `Fundamentus (ações)` etc.).
3. **Concordância singular/plural em Saúde (`issue-70/saude/tudo-ok.png` e `atencao.png`) — corrigido:** as capturas de t4 exibiam `"1 atuais"`, `"1 antigas"`. Agora exibe `"1 atual"`, `"1 antiga"`, `"1 pendente"`, `"1 investigação falha"` (ver [saude.png](saude.png)).
4. **Rodapé e aviso de saúde nas capturas anteriores (`issue-70/hoje/*.png`, `issue-72/mercado-fixture.png`, `issue-70/radar/fontes.png`) — atualizado:** como t1–t3 foram capturadas antes da t4, não tinham o link `"Saúde operacional"` no rodapé nem o banner de atenção no Hoje. As novas capturas integradas trazem ambos.
5. **Incoerências menores de microcopy mantidas (fora de regressão funcional):**
   - **Formato de data entre telas:** Hoje e Saúde usam `05 dez 2026` (`data_curta`), Mercado usa `04 dez 2026` na manchete mas `2026-12-04` (ISO) dentro da coluna Nota, e Radar usa `05/12/2026 01:45` (`%d/%m/%Y %H:%M`) com subtítulo `"Horários locais."` (em vez de `"horário da Bahia"` como na tela de Saúde).
   - **Nomes das fontes do Radar entre `/radar` e `/saude/detalhe`:** `/radar` usa `"Mercado"`, `"CVM · CDA"`, `"SEC · 13F"`, `"Histórico das gestoras"`, enquanto `/saude/detalhe` usa `"Sinais de mercado"`, `"Carteiras CDA"`, `"Carteiras 13F"`, `"Histórico de gestoras"`.
   - **Destaque de `/saude/detalhe` quando só subfonte do Radar está desabilitada:** `issue-77/README.md` descreve a tela `tudo-ok.png` como `"Rotinas habilitadas em dia"`, mas a pílula renderizada (e testada em `tests/test_saude.py`) diz `"Rotinas em dia"` porque apenas a subfonte `X` está desabilitada, enquanto o componente `radar` está `"ok"`.
   - **Selo `"Memória íntegra"` com memória ausente (`issue-70/hoje/ausente.png` e `parcial.png`):** já catalogado em `docs/roadmap/diagnostico.md` como dívida planejada para a M3.

## Artefatos nesta pasta

- [demonstrar_m1.py](demonstrar_m1.py) — script reproduzível da demonstração e cronometragem
- [demonstracao.json](demonstracao.json) — tempos e verificações de cada passo
- [testes.txt](testes.txt) — saída completa dos critérios 1–3 e de `uv run pytest -q`
- [hoje.png](hoje.png), [saude.png](saude.png), [mercado.png](mercado.png), [radar.png](radar.png)
