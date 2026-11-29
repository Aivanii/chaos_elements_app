#!/bin/bash
cd "$(dirname "$0")" || exit 1

LOG_DIR="$HOME/Library/Logs/ChaosElements"
LOG_FILE="$LOG_DIR/chaos_elements.log"
mkdir -p "$LOG_DIR"
touch "$LOG_FILE"

exec > >(tee -a "$LOG_FILE") 2>&1

echo ""
echo "=============================================="
echo "  Хроники Хаоса — запуск приложения"
echo "=============================================="
echo "Диагностический журнал: $LOG_FILE"
echo ""

if ! command -v python3 >/dev/null 2>&1; then
    echo "ОШИБКА: Python 3 не найден. Установи Python с python.org."
    read -r -n 1 -s -p "Нажми любую клавишу для закрытия..."
    exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
    echo "Создаю виртуальное окружение..."
    python3 -m venv .venv || {
        echo "ОШИБКА: не удалось создать виртуальное окружение."
        read -r -n 1 -s -p "Нажми любую клавишу для закрытия..."
        exit 1
    }
fi

echo "Проверяю и устанавливаю зависимости..."
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
if [ $? -ne 0 ]; then
    echo "ОШИБКА: не удалось установить зависимости. См. журнал выше."
    read -r -n 1 -s -p "Нажми любую клавишу для закрытия..."
    exit 1
fi

echo ""
echo "Запускаю приложение с включённой диагностикой Python..."
.venv/bin/python -X faulthandler -u main.py
APP_STATUS=$?

echo ""
echo "Приложение завершилось с кодом: $APP_STATUS"
echo "Журнал: $LOG_FILE"
echo "Если macOS показала окно 'Python quit unexpectedly', сам отчёт также может быть в:"
echo "$HOME/Library/Logs/DiagnosticReports/"
echo ""
read -r -n 1 -s -p "Нажми любую клавишу, чтобы закрыть это окно..."
exit "$APP_STATUS"
