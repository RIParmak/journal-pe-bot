# Перенос бота на VPS

Бот должен работать **в одном экземпляре**. Если локальный бот и VPS будут
запущены одновременно, Telegram будет отдавать обновления то одному, то
другому — начнутся конфликты и пропущенные сообщения.

## 1. Перед переносом

Остановите локальный бот на Windows:

```powershell
Stop-ScheduledTask -TaskName JournalPEBot
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like '*run.py*' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
```

Проверьте, что процесс остановлен:

```powershell
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like '*run.py*' }
```

## 2. Что перенести

Обязательно:

- токен бота из `.env` (строку `BOT_TOKEN=...`);
- остальные настройки из `.env` (часовой пояс, `DRY_RUN`, `SEMESTER_END` и т.д.).

По желанию — существующую базу и ключ:

- `data/bot.sqlite3` — пользователи, пароль в зашифрованном виде, план, автозаписи;
- `data/secret.key` — ключ, которым зашифрован пароль.

Если перенести только базу без ключа, пароль не расшифруется. Если не
переносить ничего, после запуска на VPS нужно снова отправить `/start` и
войти в аккаунт; план записи придётся добавить заново.

## 3. Бесплатные варианты

### Вариант A — Google Cloud Free Tier (рекомендую)

Плюсы: действительно бесплатный `e2-micro` без ограничения по времени,
нет простоя из-за неактивности. Минусы: нужна банковская карта для
верификации, бесплатные регионы только в США, 1 ГБ исходящего трафика в месяц.

1. Создайте проект в [Google Cloud Console](https://console.cloud.google.com/).
2. Включите **Compute Engine API**.
3. Создайте VM:
   - регион: `us-central1`, `us-west1` или `us-east1`;
   - тип: `e2-micro`;
   - диск: 30 ГБ, Standard persistent disk;
   - образ: Ubuntu 24.04 LTS;
   - внешний IP: эфемерный (по умолчанию).
4. В настройках биллинга создайте бюджет с оповещением, например на $1.
5. Подключитесь по SSH (кнопка в консоли или `ssh user@IP`).
6. Установите бота:

```bash
sudo apt-get update
sudo apt-get install -y git
sudo git clone https://github.com/RIParmak/journal-pe-bot.git /opt/journal-pe-bot
cd /opt/journal-pe-bot
sudo bash deploy/install.sh
```

Скрипт создаст `/opt/journal-pe-bot/.env` и попросит заполнить токен:

```bash
sudo nano /opt/journal-pe-bot/.env
```

Впишите `BOT_TOKEN=...`, сохраните и запустите скрипт ещё раз:

```bash
sudo bash /opt/journal-pe-bot/deploy/install.sh
```

Проверка:

```bash
systemctl status journal-pe-bot
journalctl -u journal-pe-bot -f
```

### Вариант B — Oracle Cloud Always Free

Плюсы: много ресурсов (2 AMD micro или до 2 OCPU / 12 ГБ ARM), 200 ГБ диска,
10 ТБ трафика. Минусы: нужна карта, часто бывает «out of host capacity»,
а простаивающие Always Free инстансы Oracle может освободить.

1. Зарегистрируйтесь на [Oracle Cloud Free Tier](https://www.oracle.com/cloud/free/).
2. Создайте Compute Instance:
   - образ: Ubuntu 24.04;
   - shape: `VM.Standard.E2.1.Micro` (AMD) или `VM.Standard.A1.Flex` (ARM);
   - публичный IP: назначить;
   - SSH-ключ: сохраните.
3. Откройте SSH-доступ (по умолчанию порт 22 уже открыт). Входящие порты
   для бота не нужны — он сам подключается к Telegram и сайту.
4. Дальше команды те же, что в варианте A:

```bash
sudo apt-get update
sudo apt-get install -y git
sudo git clone https://github.com/RIParmak/journal-pe-bot.git /opt/journal-pe-bot
cd /opt/journal-pe-bot
sudo bash deploy/install.sh
sudo nano /opt/journal-pe-bot/.env
sudo bash /opt/journal-pe-bot/deploy/install.sh
```

### Вариант C — Fly.io

Плюсы: не нужно администрировать сервер, деплой из Docker. Минусы: это не
совсем «совсем бесплатно»: после привязки карты даётся $5 кредита в месяц,
маленькая машина стоит около $2.19/мес плюс диск. Для одного бота кредита
обычно хватает.

Кратко:

```bash
curl -L https://fly.io/install.sh | sh
fly auth signup
git clone https://github.com/RIParmak/journal-pe-bot.git
cd journal-pe-bot
fly launch --no-deploy
fly volumes create data --size 1 --region fra
fly secrets set BOT_TOKEN="ваш_токен"
fly deploy
fly logs
```

Для постоянной работы отключите авто-остановку машины в `fly.toml`
(`auto_stop_machines = false`, `min_machines_running = 1`).

## 4. Установка через Docker (любой VPS)

Если на VPS уже есть Docker:

```bash
sudo apt-get update
sudo apt-get install -y git
git clone https://github.com/RIParmak/journal-pe-bot.git
cd journal-pe-bot

cp .env.example .env
nano .env                 # впишите BOT_TOKEN

mkdir -p data
sudo chown -R 1000:1000 data

docker compose up -d --build
docker compose logs -f
```

Остановка / обновление:

```bash
docker compose down
git pull
docker compose up -d --build
```

## 5. Перенос базы и ключа

С Windows на VPS (подставьте свой IP и пользователя):

```powershell
scp data/bot.sqlite3 data/secret.key user@IP:/opt/journal-pe-bot/data/
```

На VPS выдайте права:

```bash
sudo chown -R journalbot:journalbot /opt/journal-pe-bot/data
sudo chmod 600 /opt/journal-pe-bot/data/secret.key
sudo systemctl restart journal-pe-bot
```

Для Docker-варианта:

```bash
sudo chown -R 1000:1000 data
docker compose restart
```

## 6. Проверка после переноса

В Telegram:

1. `/start` — бот должен ответить.
2. `/schedule` — расписание на текущую неделю.
3. `/my` — ваши записи.
4. `/plan` — план записи.
5. `/watch` — активные автозаписи.

В логах не должно быть ошибок входа и конфликтов polling:

```bash
journalctl -u journal-pe-bot -n 50 --no-pager
```

## 7. Отключение локального автозапуска

Делайте это **только после того**, как убедились, что бот на VPS отвечает
и показывает расписание. Иначе останетесь без работающего бота.

В PowerShell от имени администратора:

```powershell
cd "C:\path\to\journal-pe-bot"
powershell -ExecutionPolicy Bypass -File .\deploy\disable-local-autostart.ps1
```

Скрипт остановит задачу `JournalPEBot`, отключит её и завершит локальный
процесс `run.py`.

Вернуть локальный автозапуск обратно:

```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\enable-local-autostart.ps1
```

## 8. Обновление

Systemd:

```bash
cd /opt/journal-pe-bot
sudo git pull
sudo systemctl restart journal-pe-bot
```

Docker:

```bash
cd journal-pe-bot
git pull
docker compose up -d --build
```

## 9. Резервная копия

База и ключ — самое важное. Сохраняйте их вместе:

```bash
cd /opt/journal-pe-bot
sudo tar czf ~/journal-pe-bot-backup-$(date +%F).tar.gz data/
```

Храните копию вне VPS. Без `data/secret.key` пароль в базе не расшифровать.

## 10. Безопасность

- `.env` должен иметь права `600`.
- `data/secret.key` — тоже `600`.
- Не коммитьте `.env`, `data/` и ключ в GitHub.
- Для бота не нужны входящие порты: только SSH для управления.
- Включите SSH-ключи вместо пароля и, по желанию, `fail2ban`.

## 11. Ограничения бесплатных тарифов

- **Google Cloud:** `e2-micro` бесплатен только в `us-central1`, `us-west1`,
  `us-east1`; 30 ГБ диска и 1 ГБ исходящего трафика в месяц. Поставьте
  бюджет-оповещение, чтобы не получить счёт за превышение.
- **Oracle Cloud:** бесплатные ресурсы могут быть недоступны в вашем регионе
  из-за нехватки мощностей; простаивающий инстанс могут освободить.
- **Fly.io:** $5 кредита в месяц; для одного бота этого обычно достаточно,
  но тарифы и условия могут меняться.

Перед выбором проверьте актуальные условия провайдера: бесплатные тарифы
меняются.
