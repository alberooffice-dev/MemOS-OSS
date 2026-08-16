#!/usr/bin/env bash
# memos-bus-runner.sh — забирает следующую задачу из ветки ops/agent-bus,
# исполняет её через Claude Code в headless-режиме, коммитит отчёт обратно.
#
# Запускается systemd-таймером. Ничего не слушает, только исходящий HTTPS к GitHub.
#
# Ожидаемое окружение (из EnvironmentFile, см. memos-bus.service):
#   BUS_DIR                 каталог клона ветки ops/agent-bus
#   WORK_DIR                каталог клона рабочей ветки с кодом
#   CLAUDE_CODE_OAUTH_TOKEN либо ANTHROPIC_API_KEY
#   BUS_MAX_COST_USD        (необязательно) потолок стоимости на задачу

set -uo pipefail

BUS_DIR="${BUS_DIR:-/opt/memos-bus/bus}"
WORK_DIR="${WORK_DIR:-/opt/memos-bus/work}"
LOG_DIR="${LOG_DIR:-/var/log/memos-bus}"
LOCK="/tmp/memos-bus-runner.lock"

mkdir -p "$LOG_DIR"
ts()  { date -Is; }
log() { printf '[%s] %s\n' "$(ts)" "$*"; }

# ── Один экземпляр за раз ────────────────────────────────────────────────
# Задача может идти дольше интервала таймера; наложение двух прогонов на один
# рабочий каталог даёт мусорный коммит и гонку за git-индекс.
exec 9>"$LOCK"
if ! flock -n 9; then
  log "предыдущий прогон ещё идёт, выхожу"
  exit 0
fi

# ── Аутентификация ───────────────────────────────────────────────────────
if [[ -z "${CLAUDE_CODE_OAUTH_TOKEN:-}${ANTHROPIC_API_KEY:-}" ]]; then
  log "ОШИБКА: не задан ни CLAUDE_CODE_OAUTH_TOKEN, ни ANTHROPIC_API_KEY"
  exit 1
fi

command -v claude >/dev/null 2>&1 || { log "ОШИБКА: claude не найден в PATH"; exit 1; }
command -v jq     >/dev/null 2>&1 || { log "ОШИБКА: jq не установлен"; exit 1; }

# ── Синхронизация шины ───────────────────────────────────────────────────
cd "$BUS_DIR" || { log "ОШИБКА: нет каталога $BUS_DIR"; exit 1; }

git fetch --quiet origin ops/agent-bus || { log "ОШИБКА: git fetch не прошёл"; exit 1; }
# Жёсткий reset, а не merge: локальных правок здесь быть не должно, а конфликт
# слияния остановил бы раннер до ручного вмешательства.
git reset --hard --quiet origin/ops/agent-bus
git clean -qfd -e results  # results мог остаться недокоммиченным после сбоя

if [[ -f "$BUS_DIR/HALT" ]]; then
  log "найден HALT — раннер остановлен"
  exit 0
fi

# ── Поиск следующей задачи ───────────────────────────────────────────────
TASK_ID=""
for d in $(find tasks -mindepth 1 -maxdepth 1 -type d 2>/dev/null | sort); do
  id="$(basename "$d")"
  [[ -f "$d/TASK.md" ]] || continue
  [[ -f "results/$id/DONE" ]] && continue
  TASK_ID="$id"
  break
done

if [[ -z "$TASK_ID" ]]; then
  log "новых задач нет"
  {
    echo "# Статус раннера"
    echo
    echo "- последняя проверка: \`$(ts)\`"
    echo "- новых задач нет"
    echo "- хост: \`$(hostname)\`"
  } > STATUS.md
  if ! git diff --quiet STATUS.md; then
    git add STATUS.md
    git -c user.name="memos-bus" -c user.email="memos-bus@localhost" \
        commit -qm "chore(bus): heartbeat $(date -u +%FT%TZ)"
    git push --quiet origin HEAD:ops/agent-bus || log "предупреждение: пуш heartbeat не прошёл"
  fi
  exit 0
fi

log "взял задачу: $TASK_ID"

TASK_DIR="$BUS_DIR/tasks/$TASK_ID"
RES_DIR="$BUS_DIR/results/$TASK_ID"
mkdir -p "$RES_DIR/raw"

# ── Параметры задачи ─────────────────────────────────────────────────────
META="$TASK_DIR/meta.json"
jq_get() { [[ -f "$META" ]] && jq -r "$1 // empty" "$META" 2>/dev/null; }

MODE="$(jq_get '.mode')";                 MODE="${MODE:-readonly}"
WORKDIR_KIND="$(jq_get '.workdir')";      WORKDIR_KIND="${WORKDIR_KIND:-bus}"
ALLOWED="$(jq_get '.allowedTools')";      ALLOWED="${ALLOWED:-Read,Glob,Grep}"
MAX_TURNS="$(jq_get '.maxTurns')";        MAX_TURNS="${MAX_TURNS:-30}"
TIMEOUT_S="$(jq_get '.timeoutSeconds')";  TIMEOUT_S="${TIMEOUT_S:-900}"

case "$WORKDIR_KIND" in
  work) RUN_CWD="$WORK_DIR" ;;
  *)    RUN_CWD="$BUS_DIR"  ;;
esac

log "режим=$MODE cwd=$RUN_CWD max-turns=$MAX_TURNS timeout=${TIMEOUT_S}s"

# Рабочая копия кода подтягивается только когда задача её действительно трогает.
if [[ "$WORKDIR_KIND" == "work" && -d "$WORK_DIR/.git" ]]; then
  git -C "$WORK_DIR" fetch --quiet origin || log "предупреждение: fetch рабочей копии не прошёл"
fi

# ── Справка по CLI: фактические флаги этой версии ────────────────────────
# Часть флагов версионно-зависима. Кладём реальный --help в отчёт, чтобы
# проектировщик правил задачи по факту, а не по предположению.
{
  echo "### claude --version"
  claude --version 2>&1
  echo
  echo "### claude --help"
  claude --help 2>&1
} > "$RES_DIR/raw/claude-cli.txt"

# ── Прогон ───────────────────────────────────────────────────────────────
PROMPT_FILE="$TASK_DIR/TASK.md"
OUT_JSON="$RES_DIR/run.json"
STDERR_FILE="$RES_DIR/raw/claude-stderr.txt"

CLAUDE_ARGS=(
  -p
  --output-format json
  --permission-mode dontAsk
  --allowedTools "$ALLOWED"
  --max-turns "$MAX_TURNS"
)
[[ -n "${BUS_MAX_COST_USD:-}" ]] && CLAUDE_ARGS+=(--max-cost-usd "$BUS_MAX_COST_USD")

log "запускаю claude…"
START_TS="$(date +%s)"

# Промпт идёт через stdin: TASK.md бывает длинным, и аргумент командной строки
# упирается в ARG_MAX задолго до 10 МБ лимита stdin.
#
# errexit здесь намеренно не включён (см. `set -uo pipefail` в шапке): ненулевой
# код возврата claude — это нормальный результат, который надо разобрать и
# записать в отчёт, а не повод оборвать раннер до публикации.
( cd "$RUN_CWD" && timeout --signal=TERM --kill-after=30 "$TIMEOUT_S" \
    claude "${CLAUDE_ARGS[@]}" < "$PROMPT_FILE" ) \
    > "$OUT_JSON" 2> "$STDERR_FILE"
EXIT_CODE=$?

DURATION=$(( $(date +%s) - START_TS ))
log "claude завершился: код=$EXIT_CODE, длительность=${DURATION}s"

# ── Разбор результата ────────────────────────────────────────────────────
RESULT_TEXT=""
COST=""
SESSION=""
if jq -e . "$OUT_JSON" >/dev/null 2>&1; then
  RESULT_TEXT="$(jq -r '.result // empty' "$OUT_JSON")"
  COST="$(jq -r '.total_cost_usd // empty' "$OUT_JSON")"
  SESSION="$(jq -r '.session_id // empty' "$OUT_JSON")"
else
  # Не JSON — значит claude упал до начала прогона (неверный флаг, аутентификация).
  # Сохраняем как есть: это и есть диагностика.
  mv "$OUT_JSON" "$RES_DIR/raw/claude-stdout-raw.txt" 2>/dev/null || true
  printf '{"parsed":false,"exit_code":%d,"duration_s":%d}\n' "$EXIT_CODE" "$DURATION" > "$OUT_JSON"
fi

# ── Отчёт ────────────────────────────────────────────────────────────────
# Claude в задаче должен записать REPORT.md сам. Если не записал — раннер
# создаёт заглушку, чтобы на той стороне не гадать, что произошло.
if [[ ! -s "$RES_DIR/REPORT.md" ]]; then
  {
    echo "# Отчёт: $TASK_ID"
    echo
    echo "> Составлен раннером: исполнитель не записал REPORT.md сам."
    echo
    echo "| | |"
    echo "|---|---|"
    echo "| код возврата | \`$EXIT_CODE\` |"
    echo "| длительность | ${DURATION} c |"
    [[ -n "$COST"    ]] && echo "| стоимость | \$$COST |"
    [[ -n "$SESSION" ]] && echo "| сессия | \`$SESSION\` |"
    echo "| хост | \`$(hostname)\` |"
    echo "| завершено | \`$(ts)\` |"
    echo
    if [[ $EXIT_CODE -eq 124 || $EXIT_CODE -eq 137 ]]; then
      echo "**Прервано по таймауту (${TIMEOUT_S} c).** Задача либо слишком велика,"
      echo "либо упёрлась в интерактивный запрос, которого в headless быть не должно."
      echo "Проверьте \`allowedTools\` в meta.json — возможно, не хватает инструмента."
      echo
    fi
    if [[ -n "$RESULT_TEXT" ]]; then
      echo "## Вывод"
      echo
      echo "$RESULT_TEXT"
      echo
    fi
    if [[ -s "$STDERR_FILE" ]]; then
      echo "## stderr"
      echo
      echo '```'
      head -c 4000 "$STDERR_FILE"
      echo '```'
    fi
  } > "$RES_DIR/REPORT.md"
fi

# Метаданные прогона рядом с ответом модели.
jq -n --argjson base "$(cat "$OUT_JSON")" \
      --arg id "$TASK_ID" --arg host "$(hostname)" --arg finished "$(ts)" \
      --argjson exit "$EXIT_CODE" --argjson dur "$DURATION" \
      '$base + {task_id:$id, host:$host, finished_at:$finished,
                exit_code:$exit, duration_s:$dur}' \
      > "$OUT_JSON.tmp" 2>/dev/null && mv "$OUT_JSON.tmp" "$OUT_JSON"

# ── Подстраховка по секретам ─────────────────────────────────────────────
# Основная защита — инструкция исполнителю маскировать. Это второй рубеж:
# grep по типовым формам ключей во всём, что собираемся коммитить.
LEAK_PATTERNS='sk-ant-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|krlk_[a-f0-9]{40,}|-----BEGIN [A-Z ]*PRIVATE KEY-----'
if grep -rIEq "$LEAK_PATTERNS" "$RES_DIR" 2>/dev/null; then
  log "ТРЕВОГА: в результатах найдено похожее на секрет — не коммичу"
  grep -rIEl "$LEAK_PATTERNS" "$RES_DIR" 2>/dev/null | while read -r f; do
    log "  подозрительный файл: $f"
  done
  {
    echo "# Отчёт: $TASK_ID — ЗАБЛОКИРОВАН"
    echo
    echo "Результаты не опубликованы: автопроверка нашла в них строки, похожие"
    echo "на секреты (ключ API, токен GitHub, приватный ключ)."
    echo
    echo "Файлы лежат на сервере в \`$RES_DIR\` и требуют ручного просмотра."
    echo "После вычистки: удалить этот файл, восстановить REPORT.md, поставить DONE."
  } > "$RES_DIR/REPORT.md"
  rm -rf "$RES_DIR/raw"
  # DONE не ставим — задача останется незакрытой, и это будет видно.
fi

[[ -f "$RES_DIR/REPORT.md" ]] && ! grep -q "ЗАБЛОКИРОВАН" "$RES_DIR/REPORT.md" && touch "$RES_DIR/DONE"

# ── Статус и публикация ──────────────────────────────────────────────────
{
  echo "# Статус раннера"
  echo
  echo "- последний прогон: \`$(ts)\`"
  echo "- задача: \`$TASK_ID\`"
  echo "- код возврата: \`$EXIT_CODE\`, длительность: ${DURATION} c"
  [[ -n "$COST" ]] && echo "- стоимость: \$$COST"
  echo "- хост: \`$(hostname)\`"
} > "$BUS_DIR/STATUS.md"

cd "$BUS_DIR"
git add -A results STATUS.md
if git diff --cached --quiet; then
  log "коммитить нечего"
else
  git -c user.name="memos-bus" -c user.email="memos-bus@localhost" \
      commit -qm "results($TASK_ID): код=$EXIT_CODE, ${DURATION}c"
  if git push --quiet origin HEAD:ops/agent-bus; then
    log "результаты опубликованы"
  else
    # Гонка с проектировщиком, запушившим новую задачу. Перебазируемся и повторяем.
    log "пуш отбит, пробую rebase"
    git fetch --quiet origin ops/agent-bus
    if git rebase --quiet origin/ops/agent-bus && git push --quiet origin HEAD:ops/agent-bus; then
      log "результаты опубликованы после rebase"
    else
      git rebase --abort 2>/dev/null || true
      log "ОШИБКА: опубликовать не удалось, результаты остались локально в $RES_DIR"
      exit 1
    fi
  fi
fi

log "готово: $TASK_ID"
