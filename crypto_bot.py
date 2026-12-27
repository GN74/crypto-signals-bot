import html
import os
import time
from datetime import datetime

import ccxt
import pandas as pd
import requests

# === НАСТРОЙКИ ===
TELEGRAM_BOT_TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN')
TELEGRAM_CHAT_ID = os.environ.get('TELEGRAM_CHAT_ID')

SYMBOLS = [
    'SOL/USDT', 'SEI/USDT', 'NEAR/USDT', 'SUI/USDT', 'AVAX/USDT',
    'RENDER/USDT', 'FET/USDT', 'WIF/USDT', 'PEPE/USDT', 'INJ/USDT',
]

# Биржи-источники данных по порядку: сначала BingX, затем запасные.
# GitHub Actions работает с американских IP, и Binance отдаёт им HTTP 451.
# Если первая биржа недоступна, бот берёт данные со следующей.
DEFAULT_EXCHANGES = ['bingx', 'mexc', 'kucoin', 'okx', 'gate']

EXCHANGE_DISPLAY_NAMES = {
    'bingx': 'BingX',
    'mexc': 'MEXC',
    'kucoin': 'KuCoin',
    'okx': 'OKX',
    'gate': 'Gate.io',
    'binance': 'Binance',
    'bybit': 'Bybit',
}

EXCHANGE_TIMEOUT_MS = 15_000

# Задержка между запросами к бирже (секунды) для избежания rate limit
REQUEST_DELAY = 0.2


def calculate_ema(prices: pd.Series, length: int) -> pd.Series:
    """Расчёт EMA."""
    return prices.ewm(span=length, adjust=False).mean()


def calculate_rsi(prices: pd.Series, length: int = 14) -> pd.Series:
    """Расчёт RSI по Уайлдеру (сглаживание RMA, как в TradingView)."""
    delta = prices.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / length, adjust=False, min_periods=length).mean()
    avg_loss = loss.ewm(alpha=1 / length, adjust=False, min_periods=length).mean()
    rs = avg_gain / avg_loss
    rsi = 100.0 - (100.0 / (1.0 + rs))
    rsi = rsi.mask((avg_loss == 0) & (avg_gain > 0), 100.0)
    rsi = rsi.mask((avg_loss == 0) & (avg_gain == 0), 50.0)
    return rsi


def format_price(price: float) -> str:
    """Цена с разумной точностью: 4 знака для обычных монет, вплоть до 10 — для мелких."""
    price = float(price)
    if abs(price) >= 1:
        return f"{price:.4f}"
    text = f"{price:.10f}".rstrip('0')
    if text.endswith('.'):
        text += '0'
    return text


def make_exchange(name: str):
    """Создать клиент ccxt по имени биржи."""
    exchange_class = getattr(ccxt, name, None)
    if exchange_class is None:
        raise ValueError(f"Неизвестная биржа ccxt: {name}")
    return exchange_class({'enableRateLimit': True, 'timeout': EXCHANGE_TIMEOUT_MS})


def get_exchange_candidates() -> list[str]:
    """Список бирж: EXCHANGE из окружения (можно через запятую), затем запасные."""
    names = []
    configured = os.environ.get('EXCHANGE', '')
    for part in configured.split(','):
        name = part.strip().lower()
        if name and name not in names:
            names.append(name)
    for name in DEFAULT_EXCHANGES:
        if name not in names:
            names.append(name)
    return names


def validate_probe_candles(candles) -> None:
    """Проверить, что пробный ответ биржи содержит пригодную свечу."""
    if not candles:
        raise ValueError("биржа вернула пустой список свечей")
    try:
        close = float(candles[-1][4])
    except (IndexError, TypeError, ValueError) as e:
        raise ValueError("биржа вернула некорректную свечу") from e
    if pd.isna(close) or close <= 0:
        raise ValueError("биржа вернула некорректную цену закрытия")


def select_exchange(candidates: list[str] | None = None):
    """Вернуть первую биржу, которая реально отвечает на запрос котировок."""
    names = list(candidates) if candidates is not None else get_exchange_candidates()
    errors = []
    for name in names:
        try:
            exchange = make_exchange(name)
            candles = exchange.fetch_ohlcv(SYMBOLS[0], timeframe='1h', limit=5)
            validate_probe_candles(candles)
            print(f"[OK] Источник данных: {EXCHANGE_DISPLAY_NAMES.get(name, name)}")
            return exchange, name
        except Exception as e:
            errors.append(f"{name}: {e}")
            print(f"[WARN] Биржа {name} недоступна: {type(e).__name__}: {e}")
    raise RuntimeError("Ни одна биржа не ответила: " + "; ".join(errors))


def send_telegram_message(message: str) -> bool:
    """Отправка сообщения в Telegram с безопасным форматированием HTML."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("[ERROR] Не заданы TELEGRAM_BOT_TOKEN или TELEGRAM_CHAT_ID")
        return False

    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        response = requests.post(
            url,
            data={
                'chat_id': TELEGRAM_CHAT_ID,
                'text': message,
                'parse_mode': 'HTML',
                'disable_web_page_preview': True,
            },
            timeout=10
        )
        if response.status_code == 200:
            print("[OK] Сообщение успешно отправлено в Telegram!")
            return True
        print(f"[ERROR] Ошибка Telegram API ({response.status_code}): {response.text}")
        return False
    except requests.exceptions.RequestException as e:
        # Не печатаем e целиком: в тексте исключения может быть URL с токеном бота.
        print(f"[WARN] Сбой сети при отправке в Telegram: {type(e).__name__}")
        return False


def check_strategy(symbol: str, exchange) -> str | None:
    """Проверка стратегии Микро-импульс для одного символа.

    Ошибки получения данных не скрываются — их обрабатывает main(), чтобы
    не выдавать сбой биржи за «рынок без сигналов».
    """
    # Тренд на 1H: цена выше EMA 21
    ohlcv_1h = exchange.fetch_ohlcv(symbol, timeframe='1h', limit=50)
    if len(ohlcv_1h) < 22:
        raise ValueError(f"{symbol}: мало свечей 1H ({len(ohlcv_1h)})")
    df_1h = pd.DataFrame(ohlcv_1h, columns=['timestamp', 'open', 'high', 'low', 'close', 'volume'])
    df_1h['ema21'] = calculate_ema(df_1h['close'], 21)
    current_price = float(df_1h['close'].iloc[-1])
    ema21 = float(df_1h['ema21'].iloc[-1])

    # RSI на 15m: зона 30–45
    ohlcv_15m = exchange.fetch_ohlcv(symbol, timeframe='15m', limit=50)
    if len(ohlcv_15m) < 15:
        raise ValueError(f"{symbol}: мало свечей 15m ({len(ohlcv_15m)})")
    df_15m = pd.DataFrame(ohlcv_15m, columns=['timestamp', 'open', 'high', 'low', 'close', 'volume'])
    df_15m['rsi'] = calculate_rsi(df_15m['close'], 14)
    rsi = float(df_15m['rsi'].iloc[-1])

    # Условия стратегии
    if current_price > ema21 and not pd.isna(rsi) and 30 <= rsi <= 45:
        safe_symbol = html.escape(symbol)
        return (
            f"✅ <b>PASS</b>: <code>{safe_symbol}</code>\n"
            f"💰 Цена: <code>{format_price(current_price)}</code>\n"
            f"📉 RSI 15m: <code>{rsi:.1f}</code>\n"
            f"📈 Цена &gt; EMA21 (1H)"
        )
    return None


def _escape(value) -> str:
    return html.escape(str(value))


def build_no_setup_message() -> str:
    return "⚠️ <b>Рынок не даёт setups по стратегии. Ждём. Капитал сохранён.</b>"


def build_all_failed_message(exchange_name: str, total: int, last_error: str) -> str:
    source = EXCHANGE_DISPLAY_NAMES.get(exchange_name, exchange_name)
    return (
        "⚠️ <b>Не удалось получить рыночные данные</b>\n\n"
        f"Ни одна из {total} монет не проверена через {_escape(source)}: "
        "это сбой источника данных, а не «рынок без сигналов».\n\n"
        f"Последняя ошибка: <code>{_escape(str(last_error)[:300])}</code>"
    )


def build_exchange_error_message(error) -> str:
    return (
        "⚠️ <b>Не удалось получить рыночные данные</b>\n\n"
        "Ни одна биржа из списка не ответила на запрос котировок.\n\n"
        f"Ошибка: <code>{_escape(str(error)[:500])}</code>"
    )


def build_partial_error_message(errors: list[tuple[str, str]]) -> str:
    failed = ", ".join(symbol for symbol, _ in errors)
    return (
        "⚠️ <b>Проверены не все монеты</b>\n\n"
        f"Не удалось проверить: <code>{_escape(failed)}</code>.\n"
        "По остальным setups не найдены."
    )


def build_signal_message(signals: list[str], errors: list[tuple[str, str]], exchange_name: str) -> str:
    source = EXCHANGE_DISPLAY_NAMES.get(exchange_name, exchange_name)
    if exchange_name == 'bingx':
        check_hint = "⚠️ <i>Проверьте график на BingX перед входом!</i>"
    else:
        check_hint = (
            f"⚠️ <i>Данные взяты с {_escape(source)}; перед входом сверьте график на BingX.</i>"
        )
    parts = [
        "🚨 <b>СИГНАЛЫ: Стратегия Микро-импульс</b>",
        "\n\n".join(signals),
        f"📡 Источник данных: {_escape(source)}",
        check_hint,
    ]
    if errors:
        failed = ", ".join(symbol for symbol, _ in errors)
        parts.append(f"⚠️ Не удалось проверить: <code>{_escape(failed)}</code>")
    return "\n\n".join(parts)


def main() -> int:
    # Проверка обязательных переменных окружения
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        raise ValueError(
            "[ERROR] TELEGRAM_BOT_TOKEN или TELEGRAM_CHAT_ID не заданы в переменных окружения!\n"
            "Убедитесь, что секреты настроены в GitHub Actions Settings -> Secrets."
        )

    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] Запуск сканирования...")

    try:
        exchange, exchange_name = select_exchange()
    except Exception as e:
        print(f"[ERROR] Не удалось выбрать биржу: {e}")
        send_telegram_message(build_exchange_error_message(e))
        return 1

    signals: list[str] = []
    errors: list[tuple[str, str]] = []

    for symbol in SYMBOLS:
        try:
            res = check_strategy(symbol, exchange)
        except Exception as e:
            print(f"[ERROR] Ошибка при проверке {symbol}: {e}")
            errors.append((symbol, str(e)))
            res = None
        if res:
            signals.append(res)
        time.sleep(REQUEST_DELAY)

    if len(errors) == len(SYMBOLS):
        msg = build_all_failed_message(exchange_name, len(SYMBOLS), errors[-1][1])
    elif signals:
        msg = build_signal_message(signals, errors, exchange_name)
    elif errors:
        msg = build_partial_error_message(errors)
    else:
        msg = build_no_setup_message()

    sent = send_telegram_message(msg)
    if not sent:
        return 1
    if errors:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
