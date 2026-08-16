#!/usr/bin/env bash
# bootstrap.sh — разворачивает раннер шины на сервере MemOS.
#
# Идемпотентен: можно запускать повторно после правок.
# Ничего не запускает автоматически — таймер включается последним шагом вручную,
# чтобы можно было сначала прогнать один цикл руками и посмотреть на результат.
#
# Запуск (от root или через sudo):
#
#   REPO_URL=https://github.com/alberooffice-dev/MemOS-OSS.git \
#   sudo -E bash bootstrap.sh
#
# Токены НЕ передаются аргументами — скрипт создаёт заготовку
# /etc/memos-bus/runner.env, которую вы заполняете редактором.

set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/alberooffice-dev/MemOS-OSS.git}"
BUS_BRANCH="${BUS_BRANCH:-ops/agent-bus}"
WORK_BRANCH="${WORK_BRANCH:-main}"
BASE="${BASE:-/opt/memos-bus}"
RUNNER_USER="${RUNNER_USER:-memosbus}"

log()  { printf '\033[1;36m[bootstrap]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[bootstrap]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[bootstrap]\033[0m %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "нужны права root: sudo -E bash bootstrap.sh"

# ── 1. Зависимости ───────────────────────────────────────────────────────
log "проверяю зависимости"
MISSING=()
for c in git jq curl flock timeout; do
  command -v "$c" >/dev/null 2>&1 || MISSING+=("$c")
done
if (( ${#MISSING[@]} )); then
  log "ставлю: ${MISSING[*]}"
  apt-get update -qq
  apt-get install -y -qq git jq curl util-linux coreutils
fi

# ── 2. Claude Code ───────────────────────────────────────────────────────
if command -v claude >/dev/null 2>&1; then
  log "claude уже установлен: $(claude --version 2>&1 | head -1)"
else
  log "ставлю Claude Code (нативный установщик, Node.js не требуется)"
  curl -fsSL https://claude.ai/install.sh | bash
  # Установщик кладёт бинарь в ~/.local/bin текущего пользователя (root).
  # Раннер работает от memosbus, поэтому нужен общедоступный путь.
  for p in /root/.local/bin/claude "$HOME/.local/bin/claude"; do
    if [[ -x "$p" ]]; then
      ln -sf "$p" /usr/local/bin/claude
      log "симлинк: /usr/local/bin/claude -> $p"
      break
    fi
  done
  command -v claude >/dev/null 2>&1 || warn "claude не появился в PATH — проверьте вручную"
fi

# ── 3. Пользователь ──────────────────────────────────────────────────────
if id "$RUNNER_USER" >/dev/null 2>&1; then
  log "пользователь $RUNNER_USER уже есть"
else
  log "создаю пользователя $RUNNER_USER"
  useradd --system --create-home --home-dir "/home/$RUNNER_USER" \
          --shell /usr/sbin/nologin "$RUNNER_USER"
fi

# ── 4. Каталоги ──────────────────────────────────────────────────────────
log "готовлю $BASE и /var/log/memos-bus"
mkdir -p "$BASE" /var/log/memos-bus /etc/memos-bus
chown -R "$RUNNER_USER:$RUNNER_USER" "$BASE" /var/log/memos-bus

# ── 5. Клоны ─────────────────────────────────────────────────────────────
# Два отдельных клона: почтовый ящик и рабочая копия кода. Разделение нужно,
# чтобы коммиты переписки не попадали в историю кода и наоборот.
clone_branch() {
  local dir="$1" branch="$2"
  if [[ -d "$dir/.git" ]]; then
    log "клон $dir уже есть, обновляю"
    sudo -u "$RUNNER_USER" git -C "$dir" fetch --quiet origin || warn "fetch для $dir не прошёл"
    return
  fi
  log "клонирую $branch -> $dir"
  if ! sudo -u "$RUNNER_USER" git clone --quiet --branch "$branch" --single-branch \
        "$REPO_URL" "$dir" 2>/dev/null; then
    warn "ветки $branch ещё нет в origin — клонирую по умолчанию"
    sudo -u "$RUNNER_USER" git clone --quiet "$REPO_URL" "$dir"
  fi
}

clone_branch "$BASE/bus"  "$BUS_BRANCH"
clone_branch "$BASE/work" "$WORK_BRANCH"

# ── 6. Скрипт раннера и настройки Claude ─────────────────────────────────
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
log "ставлю раннер из $SRC"
mkdir -p "$BASE/runner"
install -m 0755 -o "$RUNNER_USER" -g "$RUNNER_USER" \
        "$SRC/memos-bus-runner.sh" "$BASE/runner/memos-bus-runner.sh"

for d in "$BASE/bus" "$BASE/work"; do
  mkdir -p "$d/.claude"
  install -m 0644 -o "$RUNNER_USER" -g "$RUNNER_USER" \
          "$SRC/settings.json" "$d/.claude/settings.json"
done
log "разрешения Claude Code разложены в bus/.claude и work/.claude"

# ── 7. Файл окружения ────────────────────────────────────────────────────
ENV_FILE=/etc/memos-bus/runner.env
if [[ -f "$ENV_FILE" ]]; then
  log "$ENV_FILE уже есть, не трогаю"
else
  log "создаю заготовку $ENV_FILE"
  cat > "$ENV_FILE" <<EOF
# Окружение раннера шины MemOS. Права 0600 — здесь лежит токен.

BUS_DIR=$BASE/bus
WORK_DIR=$BASE/work
LOG_DIR=/var/log/memos-bus

# ─── Аутентификация Claude Code: заполнить ОДНО из двух ─────────────────
#
# Вариант А — токен подписки. Получить на машине с браузером:
#     claude setup-token
# Команда печатает токен в stdout и никуда его не сохраняет. Живёт ~год.
CLAUDE_CODE_OAUTH_TOKEN=

# Вариант Б — ключ Claude Console (поштучная оплата):
# ANTHROPIC_API_KEY=

# ─── Необязательное ──────────────────────────────────────────────────────
# Потолок стоимости одной задачи. При достижении claude выходит с кодом 2,
# сделав частичную работу. Разумная страховка от зацикливания.
# BUS_MAX_COST_USD=2.00
EOF
  chmod 0600 "$ENV_FILE"
  chown root:root "$ENV_FILE"
fi

# ── 8. systemd ───────────────────────────────────────────────────────────
log "ставлю юниты systemd"
install -m 0644 "$SRC/memos-bus.service" /etc/systemd/system/memos-bus.service
install -m 0644 "$SRC/memos-bus.timer"   /etc/systemd/system/memos-bus.timer
systemctl daemon-reload

# ── 9. sudoers ───────────────────────────────────────────────────────────
if [[ -f "$SRC/sudoers-memosbus" ]]; then
  log "проверяю синтаксис sudoers"
  if visudo -c -f "$SRC/sudoers-memosbus" >/dev/null 2>&1; then
    install -m 0440 -o root -g root "$SRC/sudoers-memosbus" /etc/sudoers.d/memosbus
    log "sudoers установлен"
  else
    warn "sudoers НЕ установлен — файл не проходит visudo -c."
    warn "Установите вручную после правки; без него часть диагностики недоступна."
  fi
fi

# ── 10. Итог ─────────────────────────────────────────────────────────────
cat <<EOF

════════════════════════════════════════════════════════════════
Базовая установка завершена. Осталось три шага, и все — вручную,
намеренно.

1. Впишите токен в $ENV_FILE
     sudo nano $ENV_FILE

2. Дайте раннеру право пушить в GitHub. От пользователя $RUNNER_USER,
   в оба клона. Проще всего — токен в URL удалённого репозитория:

     sudo -u $RUNNER_USER git -C $BASE/bus remote set-url origin \\
       https://<ТОКЕН>@github.com/alberooffice-dev/MemOS-OSS.git

   Токен нужен fine-grained, на один этот репозиторий,
   с правом Contents: read and write.

3. Прогоните один цикл руками и посмотрите лог:

     sudo systemctl start memos-bus.service
     sudo journalctl -u memos-bus.service -n 50 --no-pager

   Если отчёт появился в ветке $BUS_BRANCH — включайте таймер:

     sudo systemctl enable --now memos-bus.timer
     systemctl list-timers memos-bus.timer

Стоп-кран в любой момент:
     sudo systemctl stop memos-bus.timer
════════════════════════════════════════════════════════════════

EOF
