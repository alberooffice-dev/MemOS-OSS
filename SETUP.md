# Настройка шины: пошагово

Три части, в этом порядке. Части 1 и 2 делаются один раз.

- **Часть 1** — создать ветку `ops/agent-bus` в GitHub (на вашей машине, ~5 минут)
- **Часть 2** — развернуть раннер на сервере (~15 минут)
- **Часть 3** — дать мне доступ на запись (~2 минуты)

---

## Часть 1. Ветка шины

Выполняется в вашем локальном клоне репозитория.

```powershell
cd "D:\Dropbox\testing\!AI\MemOS"
```

Если репозиторий ещё не склонирован:

```powershell
git clone https://github.com/alberooffice-dev/MemOS-OSS.git .
```

Создаём **orphan-ветку** — у неё не будет общей истории с `main`, поэтому
переписка двух Claude не смешается с историей кода:

```powershell
git checkout --orphan ops/agent-bus
git rm -rf . --cached
git clean -fdx -e .git -e ops -e memos-diag.sh -e MemOS-OSS-PLAN.md
```

Теперь разложите содержимое каталога `ops/`, который я положил в эту папку,
в корень ветки:

```powershell
Move-Item ops\* . -Force
Remove-Item ops -Recurse -Force
```

Должно получиться:

```
BUS.md
SETUP.md
runner/
  bootstrap.sh  memos-bus-runner.sh  memos-bus.service
  memos-bus.timer  settings.json  sudoers-memosbus
tasks/
  0001-diagnostics/
    TASK.md  meta.json  memos-diag.sh
```

Скрипты пришли с CRLF, если Git настроен на автоконвертацию — на Linux это
даёт `bad interpreter: /usr/bin/env bash^M`. Подстрахуемся:

```powershell
@"
*.sh text eol=lf
*.service text eol=lf
*.timer text eol=lf
sudoers-memosbus text eol=lf
"@ | Out-File -Encoding ascii .gitattributes
```

Коммитим и пушим:

```powershell
git add -A
git commit -m "ops: шина задач Cowork <-> Claude Code + задача 0001"
git push -u origin ops/agent-bus
```

Возвращаемся на `main`, чтобы не работать в ветке шины по ошибке:

```powershell
git checkout main
```

---

## Часть 2. Раннер на сервере

### 2.1. Токен Claude Code

На машине **с браузером** (вашей, не на сервере):

```bash
claude setup-token
```

Команда откроет OAuth, напечатает токен в консоль и **никуда его не сохранит** —
скопируйте сразу. Живёт около года.

Если Claude Code локально нет, альтернатива — ключ из Claude Console
(`ANTHROPIC_API_KEY`, поштучная оплата). Тогда в файле окружения на шаге 2.3
заполняете вторую строку вместо первой.

### 2.2. Установка

На сервере:

```bash
git clone --branch ops/agent-bus --single-branch \
  https://github.com/alberooffice-dev/MemOS-OSS.git /tmp/bus-setup

cd /tmp/bus-setup
REPO_URL=https://github.com/alberooffice-dev/MemOS-OSS.git \
  sudo -E bash runner/bootstrap.sh
```

Скрипт идемпотентен — можно перезапускать. Он ставит зависимости и Claude Code,
заводит системного пользователя `memosbus` без шелла, делает два клона в
`/opt/memos-bus/` (шина и рабочая копия кода), раскладывает `settings.json`
с deny-правилами, ставит юниты systemd и — через `visudo -c` — точечные права
sudo. Автоматически он **ничего не запускает**: таймер включаете вы, после того
как посмотрите на первый прогон.

### 2.3. Токен в файл окружения

```bash
sudo nano /etc/memos-bus/runner.env
```

Заполните одну строку — `CLAUDE_CODE_OAUTH_TOKEN=` или `ANTHROPIC_API_KEY=`.
Файл уже создан с правами `0600` и владельцем root.

Стоит сразу раскомментировать потолок стоимости:

```
BUS_MAX_COST_USD=2.00
```

При достижении Claude Code выходит с кодом 2, сделав частичную работу. Дешёвая
страховка от задачи, ушедшей в цикл.

### 2.4. Право пушить в GitHub

Раннеру нужен собственный токен — отдельный от моего, чтобы отзывались они
независимо.

Создайте **fine-grained PAT**: GitHub → Settings → Developer settings →
Personal access tokens → Fine-grained tokens.

- Repository access: **Only select repositories** → `alberooffice-dev/MemOS-OSS`
- Permissions → Repository → **Contents: Read and write**
- Больше ничего. Срок — 90 дней.

```bash
sudo -u memosbus git -C /opt/memos-bus/bus remote set-url origin \
  https://<ТОКЕН>@github.com/alberooffice-dev/MemOS-OSS.git
```

Токен попадёт в `.git/config`, который читаем только пользователем `memosbus`.
Приемлемо. Если хочется строже — `git config credential.helper store` с файлом
в `0600` или SSH deploy key с правом записи.

### 2.5. Первый прогон вручную

```bash
sudo systemctl start memos-bus.service
sudo journalctl -u memos-bus.service -n 60 --no-pager
```

В логе должно быть: `взял задачу: 0001-diagnostics` → `запускаю claude…` →
`результаты опубликованы`.

Диагностика с `find` по всей файловой системе идёт несколько минут — это
нормально.

**Если что-то пошло не так**, смотрите в этом порядке:

| Симптом в логе | Причина |
|---|---|
| `не задан ни CLAUDE_CODE_OAUTH_TOKEN…` | Шаг 2.3 не сделан или файл не подхватился |
| `claude не найден в PATH` | Симлинк `/usr/local/bin/claude` не создался — проверьте `ls -la /usr/local/bin/claude` |
| `git fetch не прошёл` | Ветка `ops/agent-bus` не запушена (Часть 1) |
| `пуш отбит` | Токен раннера без прав Contents: write |
| код возврата `1`, в `raw/claude-stderr.txt` — про неизвестный флаг | Версия CLI отличается; фактический `--help` уже лежит в `raw/claude-cli.txt`, пришлите — поправлю |
| код возврата `124` | Таймаут; поднимем `timeoutSeconds` в `meta.json` |

Первый прогон в любом случае кладёт в `results/0001-diagnostics/raw/claude-cli.txt`
реальные `--version` и `--help`. Даже полностью провалившийся прогон полезен —
по нему я выверю флаги под вашу версию.

### 2.6. Включить таймер

Когда отчёт появился в ветке:

```bash
sudo systemctl enable --now memos-bus.timer
systemctl list-timers memos-bus.timer
```

Дальше шина работает сама: опрос каждые 5 минут, по одной задаче за прогон.

---

## Часть 3. Доступ на запись для меня

Чтобы я ставил задачи сам, а не через вас каждый раз.

Создайте **второй** fine-grained PAT, тем же способом, с теми же правами
(`alberooffice-dev/MemOS-OSS`, Contents: read and write), срок 90 дней.

**Не вставляйте его в чат.** Положите в файл:

```
D:\Dropbox\testing\!AI\MemOS\.gh-token
```

Одной строкой, без переносов и кавычек. Я прочитаю его из подключённой папки,
использую для `git push` и не буду выводить в ответы.

Обязательно добавьте в `.gitignore` — иначе токен уедет в репозиторий:

```powershell
Add-Content .gitignore "`n.gh-token"
```

Отозвать в любой момент: GitHub → Settings → Developer settings →
Fine-grained tokens → Revoke. Токен раннера при этом продолжит работать.

---

## Что получится

```
        Cowork (я)                          Сервер MemOS
             │                                    │
             │  git push tasks/NNNN/              │
             └──────────► GitHub ◄────────────────┘
                     ops/agent-bus      git pull, каждые 5 мин
                          ▲                       │
                          │                       ▼
                          │              claude -p < TASK.md
                          │                       │
                          └───────────────────────┘
                            git push results/NNNN/
```

Ни одного входящего соединения на сервере. Вся переписка — в git, с историей,
авторством и возможностью откатить. Стоп-кран — `systemctl stop memos-bus.timer`
или файл `HALT` в ветке.

---

## Границы, которые заложены намеренно

| Что | Как ограничено |
|---|---|
| Права раннера | Системный пользователь без шелла; sudo только на read-only команды из `/etc/sudoers.d/memosbus` |
| Что может Claude на сервере | `allowedTools` под каждую задачу + `deny`-правила в `.claude/settings.json`, которые перебивают всё остальное |
| Живой прод | Запрещены `systemctl start/stop/restart`, `docker stop/rm`, разрушительный SQL |
| Секреты | Запрещено чтение `.env`, ключей, `~/.ssh`; плюс раннер сканирует результаты на утечки и не публикует при срабатывании |
| Порча репозитория | Запрещены `push --force`, `reset --hard`, `clean`; пуш только в `ops/agent-bus` |
| Разгон стоимости | `BUS_MAX_COST_USD` и `maxTurns` на задачу |
| Зависание | `timeoutSeconds` с жёстким kill; `flock` от наложения прогонов |

Первая задача — только чтение. Права на запись в код будем расширять
по одной задаче, когда увидим, как исполнитель себя ведёт.
