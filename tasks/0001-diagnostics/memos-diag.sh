#!/usr/bin/env bash
# memos-diag.sh — снимок состояния живого инстанса MemOS.
#
# Ничего не меняет: только читает. Секреты маскируются (показывается
# длина и первые 4 символа, не значение).
#
# Запуск на хосте, где крутится MemOS:
#   bash memos-diag.sh > memos-diag.txt 2>&1
#
# Опционально, если сервер слушает не на 127.0.0.1:8000:
#   MEMOS_URL=http://127.0.0.1:8001 bash memos-diag.sh
#
# Если есть сырой токен агента — добавит проверку /agent/whoami:
#   MEMOS_PROBE_TOKEN=krlk_... bash memos-diag.sh

MEMOS_URL="${MEMOS_URL:-http://127.0.0.1:8000}"

hr()  { printf '\n════════════════════════════════════════════════════════\n%s\n════════════════════════════════════════════════════════\n' "$1"; }
sub() { printf '\n── %s\n' "$1"; }
mask() {
  local v="$1"
  if [[ -z "$v" ]]; then echo "(не задано)"
  else echo "задано, длина=${#v}, начало=${v:0:4}…"
  fi
}

hr "0. ОКРУЖЕНИЕ"
echo "host:   $(hostname 2>/dev/null)"
echo "date:   $(date -Is 2>/dev/null)"
echo "uname:  $(uname -a 2>/dev/null)"
echo "whoami: $(whoami 2>/dev/null)"

# ─────────────────────────────────────────────────────────────────────────
hr "1. ЧТО ЗА ПРОЦЕСС ОБСЛУЖИВАЕТ MemOS"

sub "процессы uvicorn/gunicorn/memos"
ps -eo pid,ppid,user,etime,cmd 2>/dev/null \
  | grep -Ei 'uvicorn|gunicorn|memos|server_api' \
  | grep -v grep || echo "(процессов не найдено)"

sub "какой ASGI-модуль в командной строке"
# Ключевой вопрос: server_api:app (базовый) или server_api_ext:app (с /agent/*)
ps -eo cmd 2>/dev/null | grep -Eo 'memos\.api\.server_api[a-z_]*:app' | sort -u \
  || echo "(модуль не определён)"

sub "systemd юниты с 'memos' в имени"
systemctl list-units --all --no-pager --type=service 2>/dev/null \
  | grep -i memos || echo "(нет или нет прав на systemctl)"

sub "ExecStart / EnvironmentFile юнита"
for u in memos memos-server memos-api memos-oss; do
  if systemctl cat "$u" >/dev/null 2>&1; then
    echo "--- юнит: $u"
    systemctl cat "$u" 2>/dev/null | grep -E 'ExecStart|EnvironmentFile|WorkingDirectory|User='
    echo "--- статус: $(systemctl is-active "$u" 2>/dev/null) / $(systemctl is-enabled "$u" 2>/dev/null)"
  fi
done

sub "порты, которые слушаются"
(ss -ltnp 2>/dev/null || netstat -ltnp 2>/dev/null) | grep -E ':(8000|8001|8080|7474|7687|6333|5432|6379)' \
  || echo "(ничего из ожидаемых портов)"

# ─────────────────────────────────────────────────────────────────────────
hr "2. ГДЕ ЛЕЖИТ КОД MemOS"

sub "python и версия пакета"
PYBIN="${PYBIN:-}"
[[ -n "$PYBIN" ]] && echo "интерпретатор задан вручную: $PYBIN"
if [[ -z "$PYBIN" ]]; then
  for cand in \
    "$(ps -eo cmd 2>/dev/null | grep -oE '/[^ ]*/bin/(python3?|uvicorn|gunicorn)' | head -1)" \
    "$(command -v python3)" ; do
    [[ -n "$cand" && -x "${cand%/uvicorn}/python" ]] && PYBIN="${cand%/uvicorn}/python" && break
    [[ -n "$cand" && -x "${cand%/gunicorn}/python" ]] && PYBIN="${cand%/gunicorn}/python" && break
    [[ -n "$cand" && -x "$cand" ]] && PYBIN="$cand" && break
  done
fi
PYBIN="${PYBIN:-python3}"
echo "интерпретатор: $PYBIN"
echo "версия: $("$PYBIN" --version 2>&1)"
echo "ВНИМАНИЕ: если MemOS запущен из conda/venv и путь выше не оттуда —"
echo "  перезапустите: PYBIN=/путь/к/env/bin/python bash memos-diag.sh"

sub "путь установки memos"
MEMOS_PATH="$("$PYBIN" -c 'import memos, os; print(os.path.dirname(memos.__file__))' 2>&1)"
echo "$MEMOS_PATH"

sub "версия пакета"
"$PYBIN" -c 'import importlib.metadata as m
for n in ("MemoryOS","memoryos","memos"):
    try: print(n, "==", m.version(n)); break
    except Exception: pass
else: print("версия не определена через metadata")' 2>&1

# ─────────────────────────────────────────────────────────────────────────
hr "3. ГЛАВНОЕ: ЕСТЬ ЛИ ФАЙЛЫ АГЕНТНОГО СЛОЯ"
echo "В git-репозитории alberooffice-dev/MemOS-OSS этих двух файлов НЕТ,"
echo "но agent_scope.py и agent_router.py их импортируют. Если они есть"
echo "здесь — их надо забрать с сервера и закоммитить, а не писать заново."

if [[ -d "$MEMOS_PATH" ]]; then
  for f in \
    "api/middleware/agent_token.py" \
    "api/agent_context_models.py" \
    "api/middleware/agent_scope.py" \
    "api/routers/agent_router.py" \
    "api/server_api_ext.py" ; do
    p="$MEMOS_PATH/$f"
    if [[ -f "$p" ]]; then
      printf '  ЕСТЬ    %-42s %7s байт  mtime=%s  sha256=%s\n' \
        "$f" "$(stat -c%s "$p" 2>/dev/null)" \
        "$(stat -c%y "$p" 2>/dev/null | cut -d. -f1)" \
        "$(sha256sum "$p" 2>/dev/null | cut -c1-16)"
    else
      printf '  НЕТ     %s\n' "$f"
    fi
  done
else
  echo "(каталог memos не найден — пропускаю)"
fi

sub "поиск agent_token.py по всей ФС (может лежать в overlay-каталоге)"
find / -name 'agent_token.py' -o -name 'agent_context_models.py' 2>/dev/null \
  | grep -v '/proc/' | head -20 || true
echo "(если пусто — файлов нигде нет)"

sub "рабочие копии репозитория"
for d in /opt/memos /opt/memos-oss /opt/MemOS /srv/memos "$HOME/memos" "$HOME/MemOS-OSS"; do
  if [[ -d "$d/.git" ]]; then
    echo "--- $d"
    git -C "$d" log --oneline -3 2>/dev/null
    echo "    remote: $(git -C "$d" remote get-url origin 2>/dev/null)"
    echo "    ветка:  $(git -C "$d" rev-parse --abbrev-ref HEAD 2>/dev/null)"
    echo "    грязные файлы:"
    git -C "$d" status --porcelain 2>/dev/null | head -20
  fi
done

# ─────────────────────────────────────────────────────────────────────────
hr "4. IMPORT-ТЕСТ (падает ли приложение на импорте)"
echo "Это и есть ответ на вопрос «работает ли /agent/*»."
"$PYBIN" - <<'PYEOF' 2>&1
import importlib, traceback
for mod in (
    "memos.api.middleware.agent_token",
    "memos.api.agent_context_models",
    "memos.api.middleware.agent_scope",
    "memos.api.routers.agent_router",
):
    try:
        importlib.import_module(mod)
        print(f"  OK      {mod}")
    except Exception as e:
        print(f"  ПАДАЕТ  {mod}: {type(e).__name__}: {e}")

print("\n--- маршруты, которые реально смонтированы ---")
for app_mod in ("memos.api.server_api_ext", "memos.api.server_api"):
    try:
        m = importlib.import_module(app_mod)
        paths = sorted({r.path for r in m.app.routes})
        agent = [p for p in paths if p.startswith("/agent")]
        print(f"  {app_mod}: всего {len(paths)} маршрутов, /agent/* -> {agent or 'НЕТ'}")
    except Exception as e:
        print(f"  {app_mod}: НЕ ИМПОРТИРУЕТСЯ — {type(e).__name__}: {e}")
PYEOF

# ─────────────────────────────────────────────────────────────────────────
hr "5. HTTP-ПРОБЫ"

sub "GET /health"
curl -s -m 10 -w '\n[HTTP %{http_code}]\n' "$MEMOS_URL/health" 2>&1 | head -20

sub "GET /docs (список путей из OpenAPI)"
curl -s -m 10 "$MEMOS_URL/openapi.json" 2>/dev/null \
  | "$PYBIN" -c 'import sys,json
try:
    d=json.load(sys.stdin); ps=sorted(d.get("paths",{}))
    print("всего путей:", len(ps))
    ag=[p for p in ps if p.startswith("/agent")]
    print("/agent/*:", ag or "НЕТ — агентный роутер не смонтирован")
except Exception as e: print("не удалось разобрать openapi.json:", e)' 2>&1

sub "GET /agent/whoami без токена (ожидается 401/403, НЕ 404)"
curl -s -m 10 -o /dev/null -w '[HTTP %{http_code}]\n' "$MEMOS_URL/agent/whoami" 2>&1
echo "  404 = роутера нет вообще | 401/403 = роутер есть, нужен токен | 200 = АУТЕНТИФИКАЦИИ НЕТ (опасно)"

if [[ -n "${MEMOS_PROBE_TOKEN:-}" ]]; then
  sub "GET /agent/whoami с токеном"
  curl -s -m 15 -w '\n[HTTP %{http_code}]\n' \
    -H "Authorization: Bearer $MEMOS_PROBE_TOKEN" \
    "$MEMOS_URL/agent/whoami" 2>&1 | head -20
fi

# ─────────────────────────────────────────────────────────────────────────
hr "6. КОНФИГУРАЦИЯ (значения замаскированы)"

sub "env-файлы"
for f in /opt/memos/.env /opt/memos-oss/.env /etc/memos/.env /etc/default/memos "$HOME/.env"; do
  [[ -f "$f" ]] && echo "  найден: $f  ($(wc -l < "$f") строк)"
done

sub "ключевые переменные из найденных env-файлов"
for f in /opt/memos/.env /opt/memos-oss/.env /etc/memos/.env /etc/default/memos; do
  [[ -f "$f" ]] || continue
  echo "--- $f"
  while IFS='=' read -r k v; do
    [[ "$k" =~ ^[[:space:]]*# || -z "$k" ]] && continue
    case "$k" in
      MEMOS_AGENT_TOKENS|MEMOS_AGENT_SCOPES)
        echo "  $k: $(mask "$v")"
        # для SCOPES полезно увидеть список принципалов без значений
        if [[ "$k" == "MEMOS_AGENT_SCOPES" && -n "$v" ]]; then
          echo "$v" | "$PYBIN" -c 'import sys,json
try:
    d=json.loads(sys.stdin.read().strip().strip("\x27\""))
    for p,g in d.items():
        print(f"      принципал={p!r} user_id={g.get(\"user_id\")!r} read={g.get(\"read\")} write={g.get(\"write\")} user_context={g.get(\"user_context\")!r} admin={g.get(\"admin\", False)}")
except Exception as e: print("      (не разобрать JSON:", e, ")")' 2>&1
        fi
        ;;
      *API_KEY*|*PASSWORD*|*SECRET*|*TOKEN*)
        echo "  $k: $(mask "$v")" ;;
      AUTH_ENABLED|AGENT_SCOPE_ENFORCED|RATE_LIMIT_ENABLED|CORS_ORIGINS|\
      MOS_EMBEDDER_*|EMBEDDING_DIMENSION|MOS_CHAT_MODEL|MOS_INTERNAL_LLM_MODEL|\
      MEMRADER_MODEL|*_API_BASE|NEO4J_*|QDRANT_*|POSTGRES_*|REDIS_*)
        echo "  $k=$v" ;;
    esac
  done < "$f"
done

sub "переменные в окружении самого процесса"
MPID="$(pgrep -f 'server_api' | head -1)"
if [[ -n "$MPID" ]]; then
  tr '\0' '\n' < "/proc/$MPID/environ" 2>/dev/null \
    | grep -E '^(AUTH_ENABLED|AGENT_SCOPE_ENFORCED|MEMOS_AGENT_|CORS_ORIGINS|MOS_|NEO4J_|QDRANT_|POSTGRES_|REDIS_)' \
    | sed -E 's/(TOKEN|KEY|PASSWORD|SECRET)S?=.*/\1=***замаскировано***/' \
    || echo "  (нет прав на чтение /proc/$MPID/environ — запустите под root)"
else
  echo "  (процесс не найден)"
fi

# ─────────────────────────────────────────────────────────────────────────
hr "7. ХРАНИЛИЩА"

sub "docker-контейнеры"
docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}' 2>&1 | head -20 \
  || echo "(docker недоступен)"

sub "проба портов"
for hp in "Neo4j:7474" "Neo4j-bolt:7687" "Qdrant:6333" "Postgres:5432" "Redis:6379"; do
  name="${hp%%:*}"; port="${hp##*:}"
  if (exec 3<>/dev/tcp/127.0.0.1/"$port") 2>/dev/null; then
    echo "  $name (127.0.0.1:$port): открыт"
    exec 3>&- 2>/dev/null
  else
    echo "  $name (127.0.0.1:$port): ЗАКРЫТ"
  fi
done

sub "Qdrant: список коллекций"
curl -s -m 5 http://127.0.0.1:6333/collections 2>/dev/null | head -c 800 || echo "(недоступен)"
echo

sub "таблица agent_cube_grants в Postgres (второй источник грантов)"
if command -v psql >/dev/null 2>&1; then
  PGPASSWORD="${POSTGRES_PASSWORD:-}" psql -h "${POSTGRES_HOST:-127.0.0.1}" \
    -U "${POSTGRES_USER:-memos}" -d "${POSTGRES_DB:-memos}" \
    -c '\d agent_cube_grants' -c 'SELECT principal, cube_id, can_read, can_write, user_id FROM agent_cube_grants ORDER BY principal;' 2>&1 | head -40
else
  echo "(psql не установлен — пропускаю)"
fi

# ─────────────────────────────────────────────────────────────────────────
hr "8. ЛОГИ (последние ошибки)"
for u in memos memos-server memos-api memos-oss; do
  if systemctl cat "$u" >/dev/null 2>&1; then
    echo "--- journalctl -u $u, последние 60 строк с ошибками"
    journalctl -u "$u" -n 400 --no-pager 2>/dev/null \
      | grep -Ei 'error|traceback|exception|403|401|ImportError|ModuleNotFound' \
      | tail -60
  fi
done

# ─────────────────────────────────────────────────────────────────────────
hr "9. АГЕНТЫ НА ЭТОМ ХОСТЕ"

sub "OpenClaw"
for h in "$HOME/.openclaw" "$HOME/.moltbot" "$HOME/.clawdbot" /opt/openclaw; do
  [[ -d "$h" ]] || continue
  echo "--- $h"
  [[ -f "$h/openclaw.json" ]] && "$PYBIN" -c "
import json
d=json.load(open('$h/openclaw.json'))
e=d.get('plugins',{}).get('entries',{})
print('  зарегистрированные плагины:', list(e))
for k,v in e.items():
    if 'memos' in k.lower():
        c=dict(v.get('config',{}))
        for s in ('apiKey','token'):
            if c.get(s): c[s]='***(len=%d)'%len(str(c[s]))
        print(f'  {k}: enabled={v.get(\"enabled\")} config={c}')
" 2>&1
  ls "$h/npm/projects" 2>/dev/null | head -10
done

sub "Hermes"
for h in "$HOME/.hermes" /opt/hermes; do
  [[ -d "$h" ]] || continue
  echo "--- $h"
  echo "  plugins/:"
  ls -la "$h/plugins" 2>/dev/null | head -20
  echo "  провайдер в config.yaml:"
  grep -A3 -E '^\s*memory:' "$h/config.yaml" 2>/dev/null || echo "  (не найдено)"
  echo "  переменные MEMOS в .env:"
  grep -E '^MEMOS' "$h/.env" 2>/dev/null | sed -E 's/(KEY|TOKEN)=.*/\1=***/' || echo "  (нет)"
done

hr "ГОТОВО"
echo "Пришлите этот вывод целиком. Секреты в нём замаскированы,"
echo "но перед отправкой всё равно просмотрите разделы 6 и 9."
