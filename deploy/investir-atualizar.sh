#!/usr/bin/env bash
# Deploy por pull. Testa fora do serviço, guarda um corte dos bancos e só
# confirma a instalação depois das verificações. EXIT recupera falhas de
# qualquer etapa que já tenha alterado o serviço.
set +x
set -euo pipefail
umask 077

REPO=/opt/investir
DADOS=/var/lib/investir
COPIAS=/var/backups/investir
SYSTEMD=/etc/systemd/system
SBIN=/usr/local/sbin
BRANCH=${INVESTIR_BRANCH:-main}  # produção segue a main
UV=/usr/local/bin/uv
RETER=${INVESTIR_COPIAS_RETER:-5}
UNITS=(investir-web.service investir-mercado.service investir-mercado.timer investir-ritual.service investir-ritual.timer investir-ritual.path investir-radar.service investir-radar.timer investir-pesquisa.service investir-pesquisa.timer investir-pesquisa-sec.service investir-pesquisa-sec.timer investir-teses.service investir-teses.timer investir-teses-leitor.service investir-teses-leitor.timer investir-terminal.service investir-terminal.timer investir-terminal-carga.service investir-terminal-carga.timer investir-terminal-falsificadores.service investir-terminal-falsificadores.timer investir-laboratorio.service investir-laboratorio.timer investir-atualizar.service investir-atualizar.timer
  investir-gestoras-ingestao.service investir-gestoras-ingestao.timer
  investir-gestoras-backfill.service investir-gestoras-backfill.timer
  investir-gestoras-ranking.service investir-gestoras-ranking.timer
  investir-gestoras-teses.service investir-gestoras-teses.timer
  investir-gestoras-catalisadores.service investir-gestoras-catalisadores.timer
  investir-gestoras-cobertura.service investir-gestoras-cobertura.timer)
# Uma fonte para os diretórios e seus modos, com os pais antes dos filhos.
DIRS=("750:$DADOS" "700:$DADOS/pesquisa" "750:$DADOS/pesquisa/brutos" "700:$DADOS/radar" "750:$DADOS/terminal" "750:$DADOS/terminal-fila" "750:$DADOS/teses" "750:$DADOS/teses/artefatos" "750:$DADOS/entrada" "750:$DADOS/laboratorio"
  "750:$DADOS/gestoras" "750:$DADOS/gestoras/benchmarks" "750:$DADOS/backups")
GATILHOS=()
TRABALHADORES=()
for u in "${UNITS[@]}"; do
  case "$u" in
    *.timer|*.path) GATILHOS+=("$u") ;;
    investir-web.service|investir-atualizar.service) ;;
    *.service) TRABALHADORES+=("$u") ;;
  esac
done

# A trava tem inode estável; não se apaga o arquivo ao liberar flock.
install -d -o root -g root -m 700 "$COPIAS"
exec 9>"$COPIAS/.atualizar.lock"
flock -n 9 || { echo "Já há uma atualização em andamento"; exit 1; }

web_ok() {
  local corpo
  systemctl is-active --quiet investir-web.service &&
    corpo=$(curl --noproxy '*' -fsS --max-time 2 http://127.0.0.1:8410/saude 2>/dev/null) &&
    [ "$corpo" = ok ]
}

aguardar_web() {
  local tentativa
  for ((tentativa=0; tentativa<15; tentativa++)); do
    if web_ok; then return 0; fi
    sleep 2
  done
  return 1
}

gatilhos_ok() {
  local u s
  for u in "${GATILHOS[@]}"; do
    s=$(systemctl is-enabled "$u" 2>/dev/null) && [ "$s" = enabled ] &&
      systemctl is-active --quiet "$u" || return 1
  done
}

instalado_em_dia() {
  local u d st
  for u in "${UNITS[@]}"; do
    [ -f "$REPO/deploy/$u" ] || continue
    cmp -s "$REPO/deploy/$u" "$SYSTEMD/$u" || return 1
  done
  cmp -s "$REPO/deploy/investir-atualizar.sh" "$SBIN/investir-atualizar" || return 1
  for d in "${DIRS[@]}"; do
    # Só os bits rwx: setgid/sticky herdados não contam (o install -d numérico
    # não os remove em diretório, e a comparação crua reaplicava o deploy a cada rodada).
    [ -d "${d#*:}" ] && st=$(stat -c '%U:%G:%a' "${d#*:}") && [ "${st%:*}" = investir:investir ] &&
      [ "$(printf '%o' $((8#${st##*:} & 8#777)))" = "${d%%:*}" ] || return 1
  done
  web_ok && gatilhos_ok
}

# O helper recebe a credencial pelo protocolo do Git, não como argumento, log
# ou variável TOKEN. Mesmo traces/erros de fetch não vão ao journal.
if ! GIT_TERMINAL_PROMPT=0 git -C "$REPO" -c credential.helper= \
    -c 'credential.helper=!sudo -u ubuntu -H gh auth git-credential' fetch -q origin "$BRANCH" >/dev/null 2>&1; then
  echo "Falha ao buscar a revisão; nenhuma versão trocada" >&2
  exit 1
fi
ATUAL=$(git -C "$REPO" rev-parse HEAD)
NOVO=$(git -C "$REPO" rev-parse FETCH_HEAD)
if [ "$ATUAL" = "$NOVO" ]; then
  instalado_em_dia && exit 0
  echo "Versão ${ATUAL:0:7} já no checkout, mas deploy desatualizado; aplicando"
else
  echo "Novo commit em $BRANCH: ${NOVO:0:7} (atual ${ATUAL:0:7})"
fi
if ! git -C "$REPO" diff --quiet || ! git -C "$REPO" diff --cached --quiet; then
  echo "Checkout com alterações locais; atualização recusada" >&2
  exit 1
fi

# No mesmo filesystem do checkout, para preservar o venv por rename (os
# entrypoints voltam a funcionar no caminho original, sem rede no rollback).
TX=$(mktemp -d "${REPO%/*}/.investir-deploy.XXXXXX")
TESTE=
SNAP=
ETAPA="testes"
SERVICO_TOCADO=0
WEB_TOCADO=0
INSTALACAO=0
VENV_TROCADO=0
VENV_EXISTIA=0
declare -A ATIVOS HABILITADOS
FALHA_ROLLBACK=0

estado_ativo() {
  local s
  s=$(systemctl is-active "$1" 2>/dev/null) || :
  case "$s" in
    active|reloading|activating|deactivating|inactive|failed|unknown) echo "$s" ;;
    *) return 1 ;;
  esac
}

estado_enable() {
  local s
  s=$(systemctl is-enabled "$1" 2>/dev/null) || :
  case "$s" in
    enabled|enabled-runtime|disabled|static|masked|masked-runtime|not-found) echo "$s" ;;
    "") [ ! -e "$SYSTEMD/$1" ] && [ ! -L "$SYSTEMD/$1" ] && echo not-found ;;
    *) return 1 ;;
  esac
}

em_execucao() {
  case "$1" in active|reloading|activating|deactivating) return 0 ;; *) return 1 ;; esac
}

parar_se_ativo() {
  local u s rc=0
  for u in "$@"; do
    s=$(estado_ativo "$u") || { rc=1; continue; }
    if em_execucao "$s"; then systemctl stop "$u" || rc=1; fi
  done
  return "$rc"
}

parar_gatilhos() {
  local u rc=0
  for u in "${GATILHOS[@]}"; do
    # Não parar o timer que agenda o próprio atualizador.
    [ "$u" = investir-atualizar.timer ] || parar_se_ativo "$u" || rc=1
  done
  return "$rc"
}

sem_jobs_escritores() {
  local jobs u
  jobs=$(systemctl list-jobs --no-legend --no-pager) || return 1
  for u in investir-web.service "${TRABALHADORES[@]}"; do
    if [[ "$jobs" == *"$u"* ]]; then return 1; fi
  done
}

trocar_checkout() {
  # Git cria arquivos novos respeitando o umask. O serviço investir precisa
  # ler o código instalado; só o staging/snapshot é privado ao root.
  (umask 022 && git -C "$REPO" checkout -q --detach "$@")
}

copia() {
  # Código e interpretador independentes do checkout e do venv em troca.
  (cd "$TX/codigo" && "$PYTHON" -E -s -B -m investir.copia "$@")
}

guardar_estado() {
  local u
  mkdir -p "$TX/anterior/units"
  printf '%s\n' "$ATUAL" > "$TX/anterior/sha"
  for u in "${UNITS[@]}"; do
    if [ -e "$SYSTEMD/$u" ] || [ -L "$SYSTEMD/$u" ]; then
      cp -a "$SYSTEMD/$u" "$TX/anterior/units/$u"
    fi
  done
  if [ -e "$SBIN/investir-atualizar" ] || [ -L "$SBIN/investir-atualizar" ]; then
    cp -a "$SBIN/investir-atualizar" "$TX/anterior/script"
  fi
  for u in "${GATILHOS[@]}" investir-web.service; do
    ATIVOS[$u]=$(estado_ativo "$u")
    case "${ATIVOS[$u]}" in activating|deactivating|reloading) return 1 ;; esac
    if [ "$u" != investir-web.service ]; then
      HABILITADOS[$u]=$(estado_enable "$u")
    fi
    printf '%s %s %s\n' "$u" "${ATIVOS[$u]}" "${HABILITADOS[$u]:--}" >> "$TX/anterior/servicos"
  done
}

# Comandos da recuperação são best effort: um erro não impede as etapas
# seguintes, mas nunca se informa sucesso se alguma delas falhar.
recuperar_com() {
  if ! "$@"; then FALHA_ROLLBACK=1; fi
}

restaurar_arquivo() {
  if [ -e "$1" ] || [ -L "$1" ]; then
    cp -a --remove-destination "$1" "$2"
  else
    rm -f "$2"
  fi
}

recuperar() {
  local u s offline=1
  echo "Falha em $ETAPA; recuperando ${ATUAL:0:7}" >&2
  if [ "$INSTALACAO" = 1 ]; then
    # A versão nova pode ter iniciado escritores. Nunca trocar bancos com
    # serviços ainda rodando; não interrompemos o próprio atualizador.
    parar_gatilhos || { FALHA_ROLLBACK=1; offline=0; }
    parar_se_ativo investir-web.service "${TRABALHADORES[@]}" || { FALHA_ROLLBACK=1; offline=0; }
    sem_jobs_escritores || { FALHA_ROLLBACK=1; offline=0; }
    for u in "${GATILHOS[@]}"; do
      s=$(estado_enable "$u") || { FALHA_ROLLBACK=1; continue; }
      if [[ "$s" == enabled* && "${HABILITADOS[$u]}" != "$s" ]]; then
        recuperar_com systemctl disable -q "$u"
      fi
      if [ "${ATIVOS[$u]}" != active ]; then recuperar_com parar_se_ativo "$u"; fi
    done

    recuperar_com trocar_checkout --force "$ATUAL"
    if [ "$VENV_TROCADO" = 1 ]; then
      if [ -e "$TX/venv" ] || [ -L "$TX/venv" ]; then
        recuperar_com rm -rf "$REPO/.venv"
        recuperar_com mv "$TX/venv" "$REPO/.venv"
      elif [ "$VENV_EXISTIA" = 0 ]; then
        recuperar_com rm -rf "$REPO/.venv"
      fi  # se o rename falhou, o venv antigo ainda está no lugar
    fi
    for u in "${UNITS[@]}"; do
      recuperar_com restaurar_arquivo "$TX/anterior/units/$u" "$SYSTEMD/$u"
    done
    recuperar_com restaurar_arquivo "$TX/anterior/script" "$SBIN/investir-atualizar"
    recuperar_com systemctl daemon-reload

    if ! copia verificar --origem "$DADOS" --referencia "$SNAP"; then
      if [ "$offline" = 1 ]; then
        # Nunca autoriza perda de eventos. Uma base íntegra (inclusive
        # memória mais nova) NÃO é revertida por falha de outra base.
        recuperar_com copia restaurar --snapshot "$SNAP" --destino "$DADOS" --offline --somente-invalidos
      else
        echo "Bancos não restaurados: não foi possível parar os escritores" >&2
        FALHA_ROLLBACK=1
      fi
    fi
    for u in "${GATILHOS[@]}"; do
      s=$(estado_enable "$u") || { FALHA_ROLLBACK=1; continue; }
      if [ "${HABILITADOS[$u]}" != "$s" ]; then
        case "${HABILITADOS[$u]}" in
          enabled) recuperar_com systemctl enable -q "$u" ;;
          enabled-runtime) recuperar_com systemctl enable -q --runtime "$u" ;;
          *) FALHA_ROLLBACK=1 ;;
        esac
      fi
    done
  fi
  if [ "$WEB_TOCADO" = 1 ] && [ "${ATIVOS[investir-web.service]}" = active ]; then
    recuperar_com systemctl restart investir-web.service
    recuperar_com aguardar_web
  fi
  # Só reativa os agendamentos que de fato estavam ativos antes.
  for u in "${GATILHOS[@]}"; do
    if [ "${ATIVOS[$u]}" = active ]; then
      recuperar_com systemctl start "$u"
      recuperar_com systemctl is-active --quiet "$u"
    fi
  done
  if [ "$FALHA_ROLLBACK" = 0 ]; then
    echo "Recuperação concluída; mantendo ${ATUAL:0:7}" >&2
  else
    echo "Recuperação incompleta: intervenção do operador necessária; estado em $TX" >&2
  fi
}

limpar_teste() {
  local worktrees
  if [ -n "$TESTE" ]; then
    worktrees=$(git -C "$REPO" worktree list --porcelain) || return 1
    if grep -Fxq "worktree $TESTE/src" <<< "$worktrees"; then
      git -C "$REPO" worktree remove --force "$TESTE/src" || return 1
    fi
    rm -rf "$TESTE" || return 1
    TESTE=
  fi
}

finalizar() {
  local rc=$?
  trap - EXIT
  # TERM/INT normais também passam por aqui; não interromper a recuperação
  # por um segundo sinal. SIGKILL/pane da máquina exige conferência externa.
  trap '' TERM INT
  set +e
  if [ "$rc" != 0 ]; then
    if [ "$SERVICO_TOCADO" = 1 ]; then
      recuperar
    else
      echo "Falha em $ETAPA; mantendo ${ATUAL:0:7}" >&2
    fi
  fi
  if ! limpar_teste; then
    echo "Falha ao limpar worktree de teste" >&2
    rc=1
  fi
  if [ "$FALHA_ROLLBACK" = 0 ] && ! rm -rf "$TX"; then
    echo "Falha ao limpar temporário de implantação" >&2
    rc=1
  fi
  exit "$rc"
}
trap finalizar EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

# Ninguém tem acesso às credenciais nem ao HOME/dados de produção por essas
# variáveis. Não usar o usuário investir: ele tem acesso às bases reais.
TESTE=$(mktemp -d)
git -C "$REPO" worktree add -q --detach "$TESTE/src" "$NOVO"
mkdir "$TESTE/home" "$TESTE/tmp" "$TESTE/dados"
chown -R nobody:nogroup "$TESTE"
runuser -u nobody -- env -i PATH=/usr/local/bin:/usr/bin:/bin \
  HOME="$TESTE/home" USER=nobody LOGNAME=nobody TMPDIR="$TESTE/tmp" \
  INVESTIR_HOME="$TESTE/dados" UV_CACHE_DIR="$TESTE/home/cache" \
  UV_PYTHON_INSTALL_DIR="$TESTE/home/python" \
  bash -c '[ "$(id -u)" != 0 ] && cd "$1" && "$2" sync -q --frozen && "$2" run -q --frozen --no-sync pytest -n auto --maxprocesses=4 -q' \
  _ "$TESTE/src" "$UV" 9>&-
limpar_teste

ETAPA="preparação da recuperação"
# Lê o helper do Git, e não da worktree que acabou de rodar como nobody.
# O helper não depende do ambiente Python que será substituído.
PYTHON=$("$UV" python find 3.12 --system --no-project)
mkdir -p "$TX/codigo/investir"
for f in copia.py store.py __init__.py; do
  git -C "$REPO" show "$NOVO:src/investir/$f" > "$TX/codigo/investir/$f"
done
guardar_estado

ETAPA="pausa dos agendamentos"
SERVICO_TOCADO=1
parar_gatilhos
# Se uma rodada longa começou antes da pausa, deixe-a concluir. O timer do
# atualizador tentará de novo; não mate uma coleta no meio para fazer deploy.
for u in "${TRABALHADORES[@]}"; do
  s=$(estado_ativo "$u")
  if em_execucao "$s"; then
    echo "Rotina em andamento; adiando atualização" >&2
    exit 1
  fi
done
if ! sem_jobs_escritores; then
  echo "Rotina agendada; adiando atualização" >&2
  exit 1
fi

ETAPA="pausa do painel"
WEB_TOCADO=1
parar_se_ativo investir-web.service

ETAPA="diretórios"
for d in "${DIRS[@]}"; do
  install -d -o investir -g investir -m "${d%%:*}" "${d#*:}"
done

ETAPA="snapshot"
SNAP=$(copia snapshot --origem "$DADOS" --destino "$COPIAS" --reter "$RETER")
cp -a "$TX/anterior" "$SNAP/deploy-anterior"

INSTALACAO=1
ETAPA="checkout"
trocar_checkout "$NOVO"
ETAPA="sincronização"
if [ -e "$REPO/.venv" ] || [ -L "$REPO/.venv" ]; then VENV_EXISTIA=1; fi
VENV_TROCADO=1
if [ "$VENV_EXISTIA" = 1 ]; then mv "$REPO/.venv" "$TX/venv"; fi
(cd "$REPO" && umask 022 && UV_PROJECT_ENVIRONMENT="$REPO/.venv" "$UV" sync -q --frozen) >/dev/null 2>&1

ETAPA="instalação das units"
for u in "${UNITS[@]}"; do
  if [ -f "$REPO/deploy/$u" ]; then install -m 644 "$REPO/deploy/$u" "$SYSTEMD/$u"; fi
done
install -m 755 "$REPO/deploy/investir-atualizar.sh" "$SBIN/investir-atualizar"

ETAPA="daemon-reload"
systemctl daemon-reload
ETAPA="verificação dos bancos"
copia verificar --origem "$DADOS" --referencia "$SNAP"
ETAPA="reinício do painel"
systemctl restart investir-web.service
ETAPA="verificação de /saude"
aguardar_web
ETAPA="ativação dos agendamentos"
systemctl enable -q --now "${GATILHOS[@]}"
ETAPA="verificação dos agendamentos"
gatilhos_ok
ETAPA="verificação final dos bancos"
copia verificar --origem "$DADOS" --referencia "$SNAP"
echo "Atualizado para ${NOVO:0:7}"
