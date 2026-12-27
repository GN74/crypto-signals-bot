# Crypto Signals Bot

Небольшой сканер рынка, который по расписанию GitHub Actions проверяет 10 криптопар по стратегии «Микро-импульс» и присылает сигналы в Telegram.

## Что проверяется

Для каждой пары из `crypto_bot.py`:

- **Тренд на 1H:** текущая цена выше EMA 21.
- **RSI 14 на 15m** (по Уайлдеру): значение в зоне 30–45.
- Если оба условия выполнены, бот отправляет сообщение с ценой и RSI в Telegram.

Пары: `SOL/USDT`, `SEI/USDT`, `NEAR/USDT`, `SUI/USDT`, `AVAX/USDT`, `RENDER/USDT`, `FET/USDT`, `WIF/USDT`, `PEPE/USDT`, `INJ/USDT`.

## Источник данных

Данные берутся через [ccxt](https://github.com/ccxt/ccxt). Порядок бирж:

1. BingX
2. MEXC
3. KuCoin
4. OKX
5. Gate.io

Бот выбирает первую биржу, которая ответила на пробный запрос котировок и вернула корректную свечу. Это нужно, потому что GitHub Actions запускает задачи с американских IP, а Binance отдаёт им `HTTP 451` — раньше из-за этого бот каждый раз писал «Рынок не даёт setups», хотя на самом деле не мог получить ни одной свечи. Если все биржи недоступны, в Telegram уходит сообщение об ошибке данных, а запуск завершается с ошибкой. Если не проверилась только часть монет, в сообщении перечисляются непроверенные монеты, а запуск тоже завершается с ошибкой — «честный» прогон не должен выглядеть зелёным.

Порядок можно переопределить переменной окружения `EXCHANGE` (одно имя или несколько через запятую, например `EXCHANGE=kucoin,bingx`).

## Запуск в GitHub Actions

Workflow `.github/workflows/main.yml`:

- запускается по расписанию каждые 2 часа в `03,05,07,09,11,13,15,17` UTC;
- также запускается вручную через **Actions → Crypto Signals Scanner → Run workflow**;
- выполняет тесты (`python -m unittest discover -s tests -v`), затем запускает `crypto_bot.py`.

В настройках репозитория **Settings → Secrets and variables → Actions** должны быть заданы секреты:

- `TELEGRAM_BOT_TOKEN` — токен бота от [@BotFather](https://t.me/BotFather);
- `TELEGRAM_CHAT_ID` — ID чата, куда присылать сообщения.

## Локальный запуск

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate

pip install -r requirements.txt

# PowerShell
$env:TELEGRAM_BOT_TOKEN = "..."
$env:TELEGRAM_CHAT_ID = "..."
python crypto_bot.py

# Тесты (без сети и без Telegram)
python -m unittest discover -s tests -v
```

## Файлы

- `crypto_bot.py` — логика стратегии, выбор биржи, отправка в Telegram.
- `tests/test_crypto_bot.py` — юнит-тесты с моками (расчёт RSI, форматирование цены, выбор биржи, честные сообщения об ошибках).
- `.github/workflows/main.yml` — расписание и запуск.

## Примечание

Сигналы — не финансовая рекомендация. Перед входом проверьте график на BingX.
