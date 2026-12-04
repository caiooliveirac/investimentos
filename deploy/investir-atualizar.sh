#!/usr/bin/env bash
# Deploy por "pull": o servidor verifica o branch de produção no GitHub e, se houver commit novo,
# instala numa cópia, roda os testes e só então troca a versão e reinicia o painel.
# Nada entra no servidor de fora; uma versão com teste falhando nunca vai para o ar.
set -euo pipefail

REPO=/opt/investir
BRANCH=${INVESTIR_BRANCH:-producao}
UV=/usr/local/bin/uv
TOKEN=$(sudo -u ubuntu gh auth token)
GIT=(git -C "$REPO" -c "credential.helper=!f(){ echo username=x-access-token; echo password=$TOKEN; }; f")

"${GIT[@]}" fetch -q origin "$BRANCH"
ATUAL=$(git -C "$REPO" rev-parse HEAD)
NOVO=$(git -C "$REPO" rev-parse FETCH_HEAD)
[ "$ATUAL" = "$NOVO" ] && exit 0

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
for u in investir-web.service investir-mercado.service investir-mercado.timer investir-ritual.service investir-ritual.timer investir-ritual.path investir-radar.service investir-radar.timer investir-pesquisa.service investir-pesquisa.timer investir-teses.service investir-teses.timer investir-atualizar.service investir-atualizar.timer; do
  [ -f "$REPO/deploy/$u" ] && install -m 644 "$REPO/deploy/$u" /etc/systemd/system/
done
install -m 755 "$REPO/deploy/investir-atualizar.sh" /usr/local/sbin/investir-atualizar
# Estudo: catalisadores e laboratório (cada serviço só grava no próprio diretório, que precisa existir antes)
for u in investir-catalisadores.service investir-catalisadores.timer investir-laboratorio.service investir-laboratorio.timer; do
  [ -f "$REPO/deploy/$u" ] && install -m 644 "$REPO/deploy/$u" /etc/systemd/system/
done
install -d -o investir -g investir -m 750 /var/lib/investir/catalisadores /var/lib/investir/laboratorio
systemctl daemon-reload
systemctl enable -q --now investir-mercado.timer investir-ritual.timer investir-ritual.path investir-radar.timer investir-pesquisa.timer investir-teses.timer investir-atualizar.timer
# oficina de teses: diretório gravável pelo painel (precisa existir antes do painel subir)
install -d -o investir -g investir -m 750 /var/lib/investir/teses /var/lib/investir/teses/artefatos /var/lib/investir/entrada
systemctl enable -q --now investir-catalisadores.timer investir-laboratorio.timer
systemctl restart investir-web
echo "Atualizado para ${NOVO:0:7}"
