#!/usr/bin/env bash
# Deploy por "pull": o servidor verifica a main no GitHub e, se houver commit novo,
# instala numa cópia, roda os testes e só então troca a versão e reinicia o painel.
# Nada entra no servidor de fora; uma versão com teste falhando nunca vai para o ar.
set -euo pipefail

REPO=/opt/investir
BRANCH=${INVESTIR_BRANCH:-main}  # a produção segue a main (INVESTIR_BRANCH sobrescreve)
UV=/usr/local/bin/uv
TOKEN=$(sudo -u ubuntu gh auth token)
GIT=(git -C "$REPO" -c "credential.helper=!f(){ echo username=x-access-token; echo password=$TOKEN; }; f")

UNITS=(investir-web.service investir-mercado.service investir-mercado.timer investir-ritual.service investir-ritual.timer investir-ritual.path investir-radar.service investir-radar.timer investir-pesquisa.service investir-pesquisa.timer investir-teses.service investir-teses.timer investir-terminal.service investir-terminal.timer investir-terminal-carga.service investir-terminal-carga.timer investir-terminal-falsificadores.service investir-terminal-falsificadores.timer investir-laboratorio.service investir-laboratorio.timer investir-atualizar.service investir-atualizar.timer
  investir-gestoras-ingestao.service investir-gestoras-ingestao.timer
  investir-gestoras-backfill.service investir-gestoras-backfill.timer
  investir-gestoras-ranking.service investir-gestoras-ranking.timer
  investir-gestoras-teses.service investir-gestoras-teses.timer
  investir-gestoras-catalisadores.service investir-gestoras-catalisadores.timer
  investir-gestoras-cobertura.service investir-gestoras-cobertura.timer)
DIRS=(/var/lib/investir/pesquisa /var/lib/investir/radar /var/lib/investir/terminal /var/lib/investir/terminal-fila /var/lib/investir/teses /var/lib/investir/teses/artefatos /var/lib/investir/entrada /var/lib/investir/laboratorio
  /var/lib/investir/gestoras /var/lib/investir/gestoras/benchmarks /var/lib/investir/backups /var/lib/investir/pesquisa/brutos)

# A versão no ar já tem tudo instalado? (units e script iguais aos do repositório e diretórios graváveis criados)
instalado_em_dia() {
  local u d
  for u in "${UNITS[@]}"; do
    [ -f "$REPO/deploy/$u" ] || continue
    cmp -s "$REPO/deploy/$u" "/etc/systemd/system/$u" || return 1
  done
  cmp -s "$REPO/deploy/investir-atualizar.sh" /usr/local/sbin/investir-atualizar || return 1
  for d in "${DIRS[@]}"; do [ -d "$d" ] || return 1; done
}

"${GIT[@]}" fetch -q origin "$BRANCH"
ATUAL=$(git -C "$REPO" rev-parse HEAD)
NOVO=$(git -C "$REPO" rev-parse FETCH_HEAD)
if [ "$ATUAL" = "$NOVO" ]; then
  # Sem commit novo. Mas quem instala uma versão é o script da versão ANTERIOR (o que está rodando): units, timers e
  # diretórios que só a versão nova conhece ficariam de fora até o próximo commit. Aqui o script novo converge.
  instalado_em_dia && exit 0
  echo "Versão ${ATUAL:0:7} já no ar, mas units/diretórios do deploy estão desatualizados; aplicando"
else
  echo "Novo commit em $BRANCH: ${NOVO:0:7} (atual ${ATUAL:0:7})"
  TESTE=$(mktemp -d)
  trap 'rm -rf "$TESTE"' EXIT
  git -C "$REPO" worktree add -q --detach "$TESTE/src" "$NOVO"
  ( cd "$TESTE/src" && "$UV" sync -q --frozen && "$UV" run -q pytest -q ) || {
    echo "Testes falharam em ${NOVO:0:7}; mantendo ${ATUAL:0:7}"
    git -C "$REPO" worktree remove --force "$TESTE/src"
    exit 1
  }
  git -C "$REPO" worktree remove --force "$TESTE/src"

  git -C "$REPO" checkout -q --detach "$NOVO"
  ( cd "$REPO" && "$UV" sync -q --frozen )
fi
for u in "${UNITS[@]}"; do
  [ -f "$REPO/deploy/$u" ] && install -m 644 "$REPO/deploy/$u" /etc/systemd/system/
done
install -m 755 "$REPO/deploy/investir-atualizar.sh" /usr/local/sbin/investir-atualizar
# Laboratório: só grava no próprio diretório
install -d -o investir -g investir -m 750 /var/lib/investir/laboratorio
# Bases de pesquisa (inclusive carga do terminal) e radar: ReadWritePaths antes das units.
install -d -o investir -g investir -m 700 /var/lib/investir/pesquisa /var/lib/investir/radar
# terminal de research: diretórios graváveis pelo trabalhador e pela fila (precisam existir antes do timer e do painel)
install -d -o investir -g investir -m 750 /var/lib/investir/terminal /var/lib/investir/terminal-fila
# oficina de teses: diretório gravável pelo painel (precisa existir antes do painel subir)
install -d -o investir -g investir -m 750 /var/lib/investir/teses /var/lib/investir/teses/artefatos /var/lib/investir/entrada
# As units novas aguardam o marcador criado pelo operador depois de verificar o backup.
install -d -o investir -g investir -m 750 /var/lib/investir/gestoras /var/lib/investir/gestoras/benchmarks /var/lib/investir/backups /var/lib/investir/radar /var/lib/investir/pesquisa /var/lib/investir/pesquisa/brutos
systemctl daemon-reload
systemctl enable -q --now investir-mercado.timer investir-ritual.timer investir-radar.timer investir-ritual.path investir-pesquisa.timer investir-teses.timer investir-terminal.timer investir-terminal-carga.timer investir-terminal-falsificadores.timer investir-laboratorio.timer investir-atualizar.timer
systemctl enable -q --now investir-gestoras-ingestao.timer investir-gestoras-backfill.timer investir-gestoras-ranking.timer investir-gestoras-teses.timer investir-gestoras-catalisadores.timer investir-gestoras-cobertura.timer
systemctl restart investir-web
echo "Atualizado para ${NOVO:0:7}"
