# Evidências da issue #73 (M1/t3, recorte Radar)

Capturas da página real `/radar` renderizada pelo `TestClient(create_app(require_auth=False))`
em um `INVESTIR_HOME` temporário, **sem patrimônio, credenciais ou dados pessoais**.
O HTML e os assets estáticos locais foram servidos em loopback; Chromium headless, sem GPU.
Não foi executada nenhuma coleta externa nem acessado ambiente de produção.

- [Fontes em desktop (1220 × 970)](../issue-70/radar/fontes.png), 120 KiB, no caminho de evidência da missão #70.
- [Fontes em celular (390 × 1440)](fontes-mobile.png), 107 KiB; as duas datas ficam visíveis sem rolagem horizontal do bloco.

Fixture: registros de coleta artificiais, inseridos com `registrar_coleta` em SQLite descartável,
com horários relativos à data da demonstração. O mercado tem sucesso com novidades; um feed tem
erro HTTP 503 depois de sucesso anterior, enquanto outro termina sem novidades; CDA está dentro
da cadência mensal; 13F e X estão desabilitados por falta de configuração; discussões terminam
sem novidades; histórico tem erro depois de sucesso anterior antigo. O marcador **Antigo** aparece
nos últimos sucessos que não devem ser apresentados como atuais, inclusive o 13F após a desabilitação.
O link de detalhes expande as subfontes registradas; X fica sempre visível na tabela principal.
O identificador `dev@local` da captura é o usuário artificial do modo de teste.

![Fontes na tela do Radar](../issue-70/radar/fontes.png)

As fixtures automatizadas estão em `tests/test_radar.py`. Este material demonstra apenas o
contrato local e a interface. Operação real e a demonstração de ponta a ponta da missão #70
continuam pendentes do aceite após integração/implantação automática.

## Verificação

- `uv run pytest -q tests/test_radar.py`: **49 passaram**, em 4,16 s.
- `uv run pytest -q`: **317 passaram**, em 58,21 s.
- Ambos os comandos emitiram apenas o aviso de depreciação do `TestClient` da Starlette
  por usar httpx (já presente, sem falhas).
