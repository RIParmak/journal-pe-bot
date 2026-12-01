#!/usr/bin/env bash
# Установка бота на Ubuntu/Debian как systemd-сервиса.
# Запуск: sudo bash deploy/install.sh
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/journal-pe-bot}"
APP_USER="${APP_USER:-journalbot}"
REPO_URL="${REPO_URL:-https://github.com/RIParmak/journal-pe-bot.git}"

if [[ "${EUID}" -ne 0 ]]; then
    echo "Запустите от root: sudo bash deploy/install.sh"
    exit 1
fi

echo "==> Установка системных пакетов"
apt-get update
apt-get install -y python3 python3-venv python3-pip git ca-certificates

if ! id "${APP_USER}" >/dev/null 2>&1; then
    echo "==> Создание пользователя ${APP_USER}"
    useradd --system --no-create-home --shell /usr/sbin/nologin "${APP_USER}"
fi

if [[ ! -d "${APP_DIR}/.git" ]]; then
    echo "==> Клонирование репозитория в ${APP_DIR}"
    mkdir -p "$(dirname "${APP_DIR}")"
    git clone "${REPO_URL}" "${APP_DIR}"
else
    echo "==> Обновление репозитория"
    git -C "${APP_DIR}" pull --ff-only
fi

git config --global --add safe.directory "${APP_DIR}" || true

echo "==> Виртуальное окружение и зависимости"
python3 -m venv "${APP_DIR}/.venv"
"${APP_DIR}/.venv/bin/python" -m pip install --upgrade pip
"${APP_DIR}/.venv/bin/pip" install -r "${APP_DIR}/requirements.txt"

mkdir -p "${APP_DIR}/data"
chown -R "${APP_USER}:${APP_USER}" "${APP_DIR}"

if [[ ! -f "${APP_DIR}/.env" ]]; then
    cp "${APP_DIR}/.env.example" "${APP_DIR}/.env"
    chown "${APP_USER}:${APP_USER}" "${APP_DIR}/.env"
    chmod 600 "${APP_DIR}/.env"
    echo
    echo "Создан ${APP_DIR}/.env"
    echo "Впишите BOT_TOKEN и при необходимости другие настройки:"
    echo "  nano ${APP_DIR}/.env"
    echo "Затем запустите скрипт ещё раз:"
    echo "  sudo bash ${APP_DIR}/deploy/install.sh"
    exit 1
fi

if ! grep -Eq '^BOT_TOKEN=.+$' "${APP_DIR}/.env"; then
    echo "BOT_TOKEN не задан в ${APP_DIR}/.env"
    echo "Откройте файл и добавьте токен: nano ${APP_DIR}/.env"
    exit 1
fi

chmod 600 "${APP_DIR}/.env" || true
chmod 600 "${APP_DIR}/data/secret.key" 2>/dev/null || true

echo "==> Установка systemd-сервиса"
install -m 0644 "${APP_DIR}/deploy/journal-pe-bot.service" /etc/systemd/system/journal-pe-bot.service
sed -i "s|/opt/journal-pe-bot|${APP_DIR}|g" /etc/systemd/system/journal-pe-bot.service
sed -i "s|User=journalbot|User=${APP_USER}|g; s|Group=journalbot|Group=${APP_USER}|g" /etc/systemd/system/journal-pe-bot.service

systemctl daemon-reload
systemctl enable --now journal-pe-bot
systemctl --no-pager --full status journal-pe-bot || true

echo
echo "Готово."
echo "Логи:    journalctl -u journal-pe-bot -f"
echo "Статус:  systemctl status journal-pe-bot"
echo "Рестарт: systemctl restart journal-pe-bot"
