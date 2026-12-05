# Issue 77 — saúde operacional

Capturas da página real `/saude/detalhe` em Chromium headless (1366 × 1990,
sem GPU), com `INVESTIR_HOME` temporário, relógio de demonstração fixado
em 05/12/2026 às 08h (Bahia), fontes simuladas e sem acesso a serviços reais.
As duas imagens também ficam em `docs/evidencias/issue-70/saude/`.

Reprodução local: `uv run python docs/evidencias/issue-77/capturar_saude.py`.
O script usa as fixtures de `tests/test_saude.py`, confere os estados no JSON
antes da captura e verifica que as sentinelas de privacidade não estão nas
respostas. O navegador acessa o app em loopback no modo local já existente;
os testes de web são feitos separadamente com JWT assinado, audiência,
emissor e lista de e-mails de teste.

## Rotinas habilitadas em dia

![Saúde em dia com dados artificiais](tudo-ok.png)

Ritual válido no dia, coleta e notas referentes à sexta-feira (a consulta
é sábado), pesquisa dentro da semana de tolerância e trabalhador da fila
com sucesso recente mesmo sem pedidos. Radar sem novidades conta como
sucesso; o 13F de 60 dias e CDA/histórico de 20 dias continuam dentro
da cadência. X está explicitamente desabilitado, sem falsear as demais fontes.

## Atenção

![Saúde com atraso, parcial, falha e base ausente](atencao.png)

Ritual anterior, mercado/notas da quarta-feira, Radar com feeds atrasados,
CDA parcial e discussões com falha, pesquisa sem base e trabalhador da fila
que falhou após um sucesso recente. O 13F continua em dia. Datas de tentativa
e sucesso permanecem separadas, com idade relativa. Nada é preenchido
artificialmente na base ausente.

As capturas não representam patrimônio ou operação de produção. O aceite
operacional da missão depende da coleta real e da medição após a integração
e implantação automática.
