#!/usr/bin/env bash
# create-bus-branch.sh — создаёт ветку ops/agent-bus и заливает в неё содержимое
# каталога ops/. Вариант для запуска НА СЕРВЕРЕ, когда ставить git на Windows
# не хочется.
#
# Предполагается, что каталог ops/ уже скопирован на сервер (scp), и этот скрипт
# лежит внутри него.
#
# Запуск:
#     cd ~/ops
#     bash create-bus-branch.sh
#
# Повторный запуск безопасен: ветка пересобирается из ops/ заново.

set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/alberooffice-dev/MemOS-OSS.git}"
BRANCH="${BRANCH:-ops/agent-bus}"
OPS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TEMP_DIR="$(mktemp -d /tmp/memos-bus-setup.XXXXXX)"

say()  { printf '\033[1;36m[bus]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[bus]\033[0m %s\n' "$*"; }
die()  { printf '\n\033[1;31m[bus] ОШИБКА:\033[0m %s\n' "$*" >&2; rm -rf "$TEMP_DIR"; exit 1; }

trap 'rm -rf "$TEMP_DIR"' EXIT

command -v git >/dev/null 2>&1 || die "git не установлен: sudo apt-get install -y git"

for p in BUS.md SETUP.md runner tasks; do
  [[ -e "$OPS_DIR/$p" ]] || die "в каталоге скрипта нет '$p'. Скопирован ли ops/ целиком?"
done
say "исходники беру из: $OPS_DIR"

# ── Учётные данные для пуша ──────────────────────────────────────────────
# На сервере интерактивного логина в GitHub нет, поэтому нужен токен.
if [[ -z "${GITHUB_TOKEN:-}" ]]; then
  cat <<'EOF'

Нужен токен GitHub с правом записи (Contents: read and write).
Это тот же fine-grained PAT, что и для раннера, — можно взять токен №1.

Введите его (ввод не отображается):
EOF
  read -rs GITHUB_TOKEN
  echo
  [[ -n "$GITHUB_TOKEN" ]] || die "токен не введён"
fi

# Токен подставляется в URL только для этой команды и не пишется в конфиг.
PUSH_URL="$(printf '%s' "$REPO_URL" | sed -E "s#https://#https://${GITHUB_TOKEN}@#")"

# ── Временный клон ───────────────────────────────────────────────────────
say "клонирую во временную папку: $TEMP_DIR"
git clone --quiet "$REPO_URL" "$TEMP_DIR" || die "git clone не прошёл"

cd "$TEMP_DIR"

# Orphan — без общей истории с main: переписка не смешивается с историей кода.
say "создаю orphan-ветку $BRANCH"
git checkout --quiet --orphan "$BRANCH"

say "очищаю рабочее дерево (временная папка, репозиторий не пострадает)"
git rm -rq --cached . 2>/dev/null || true
find . -mindepth 1 -maxdepth 1 ! -name .git -exec rm -rf {} +

say "копирую содержимое ops/ в корень ветки"
cp -R "$OPS_DIR"/. .
rm -f create-bus-branch.sh create-bus-branch.ps1

say "фиксирую LF для скриптов и юнитов"
cat > .gitattributes <<'EOF'
* text=auto eol=lf
*.sh text eol=lf
*.service text eol=lf
*.timer text eol=lf
sudoers-memosbus text eol=lf
*.ps1 text eol=crlf
EOF

# Файлы могли приехать с Windows через scp с CRLF — нормализуем на месте,
# .gitattributes влияет на будущие checkout, а не на то, что уже лежит.
if command -v sed >/dev/null 2>&1; then
  find . -path ./.git -prune -o -type f \
       \( -name '*.sh' -o -name '*.service' -o -name '*.timer' -o -name 'sudoers-*' \) \
       -print0 | xargs -0 -r sed -i 's/\r$//'
  say "CRLF вычищен из shell-скриптов и юнитов"
fi
chmod +x runner/*.sh tasks/*/*.sh 2>/dev/null || true

say "коммичу"
git add -A
git -c user.name="memos-bus-setup" -c user.email="setup@localhost" \
    commit --quiet -m "ops: task bus Cowork <-> Claude Code + task 0001 (diagnostics)"

say "пушу ветку $BRANCH"
if ! git push --quiet --force-with-lease "$PUSH_URL" "HEAD:$BRANCH" 2>/tmp/bus-push-err; then
  warn "вывод git push:"
  sed -E "s#https://[^@]+@#https://***@#g" /tmp/bus-push-err >&2 || true
  rm -f /tmp/bus-push-err
  die "пуш не прошёл. Проверьте, что у токена есть Contents: read and write на этот репозиторий."
fi
rm -f /tmp/bus-push-err

say "улетело в ветку:"
git ls-tree -r --name-only HEAD | sed 's/^/       /'

cat <<EOF

============================================================
 Ветка $BRANCH создана.

 Проверьте: https://github.com/alberooffice-dev/MemOS-OSS/tree/ops/agent-bus

 Дальше — Часть 4.2: установка раннера.
============================================================
EOF
