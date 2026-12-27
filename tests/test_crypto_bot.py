import unittest
from unittest.mock import patch

import pandas as pd

import crypto_bot


def make_candles(closes):
    return [
        [1_700_000_000_000 + index * 60_000, close, close + 1, close - 1, close, 100.0]
        for index, close in enumerate(closes)
    ]


class FakeExchange:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    def fetch_ohlcv(self, symbol, timeframe='1m', limit=None):
        self.calls.append((symbol, timeframe, limit))
        if self.error is not None:
            raise self.error
        if timeframe == '1h':
            return make_candles([100 + index for index in range(50)])
        return make_candles([100 + (index % 2) for index in range(50)])


class SymbolsAndIndicatorsTest(unittest.TestCase):
    def test_symbols_use_render_instead_of_delisted_rndr(self):
        self.assertIn('RENDER/USDT', crypto_bot.SYMBOLS)
        self.assertFalse(any(symbol.startswith('RNDR/') for symbol in crypto_bot.SYMBOLS))

    def test_rsi_is_100_for_only_growth_and_0_for_only_falls(self):
        rising = pd.Series(range(1, 40), dtype=float)
        falling = pd.Series(range(40, 1, -1), dtype=float)
        self.assertAlmostEqual(float(crypto_bot.calculate_rsi(rising).iloc[-1]), 100.0, places=6)
        self.assertAlmostEqual(float(crypto_bot.calculate_rsi(falling).iloc[-1]), 0.0, places=6)

    def test_rsi_is_neutral_50_for_flat_prices(self):
        flat = pd.Series([100.0] * 40)
        self.assertAlmostEqual(float(crypto_bot.calculate_rsi(flat).iloc[-1]), 50.0, places=6)

    def test_format_price_does_not_hide_small_coin_prices(self):
        self.assertEqual(crypto_bot.format_price(3.77e-06), '0.00000377')
        self.assertEqual(crypto_bot.format_price(59.92), '59.9200')


class CheckStrategyTest(unittest.TestCase):
    def test_signal_found_when_price_above_ema_and_rsi_in_zone(self):
        exchange = FakeExchange()
        candles = [40.0] * 50
        with patch.object(crypto_bot, 'calculate_rsi', return_value=pd.Series(candles)):
            result = crypto_bot.check_strategy('SOL/USDT', exchange)
        self.assertIsNotNone(result)
        self.assertIn('SOL/USDT', result)
        self.assertIn('PASS', result)
        self.assertIn('149.0000', result)

    def test_no_signal_when_rsi_outside_zone(self):
        exchange = FakeExchange()
        candles = [60.0] * 50
        with patch.object(crypto_bot, 'calculate_rsi', return_value=pd.Series(candles)):
            result = crypto_bot.check_strategy('SOL/USDT', exchange)
        self.assertIsNone(result)

    def test_fetch_error_is_not_swallowed(self):
        exchange = FakeExchange(error=RuntimeError('451 restricted location'))
        with self.assertRaises(RuntimeError):
            crypto_bot.check_strategy('SOL/USDT', exchange)


class ExchangeSelectionTest(unittest.TestCase):
    def test_prefers_bingx_when_it_responds(self):
        bingx = FakeExchange()
        with patch.object(crypto_bot, 'make_exchange', return_value=bingx) as factory:
            exchange, name = crypto_bot.select_exchange()
        self.assertIs(exchange, bingx)
        self.assertEqual(name, 'bingx')
        self.assertEqual(factory.call_args_list[0].args, ('bingx',))

    def test_falls_back_when_bingx_returns_451(self):
        bingx = FakeExchange(error=RuntimeError('451 restricted location'))
        mexc = FakeExchange()
        created = []

        def fake_make_exchange(name):
            created.append(name)
            return bingx if name == 'bingx' else mexc

        with patch.object(crypto_bot, 'make_exchange', side_effect=fake_make_exchange):
            exchange, name = crypto_bot.select_exchange()
        self.assertIs(exchange, mexc)
        self.assertEqual(name, 'mexc')
        self.assertEqual(created[:2], ['bingx', 'mexc'])

    def test_falls_back_when_exchange_returns_empty_candles(self):
        class EmptyExchange(FakeExchange):
            def fetch_ohlcv(self, symbol, timeframe='1m', limit=None):
                return []

        mexc = FakeExchange()

        def fake_make_exchange(name):
            return EmptyExchange() if name == 'bingx' else mexc

        with patch.object(crypto_bot, 'make_exchange', side_effect=fake_make_exchange):
            exchange, name = crypto_bot.select_exchange()
        self.assertIs(exchange, mexc)
        self.assertEqual(name, 'mexc')

    def test_raises_when_no_exchange_is_available(self):
        def fake_make_exchange(name):
            return FakeExchange(error=RuntimeError(f'{name} unavailable'))

        with patch.object(crypto_bot, 'make_exchange', side_effect=fake_make_exchange):
            with self.assertRaises(RuntimeError):
                crypto_bot.select_exchange(['bingx', 'mexc'])


class MainTest(unittest.TestCase):
    def setUp(self):
        self.patches = [
            patch.object(crypto_bot, 'TELEGRAM_BOT_TOKEN', 'token'),
            patch.object(crypto_bot, 'TELEGRAM_CHAT_ID', 'chat'),
            patch.object(crypto_bot.time, 'sleep'),
        ]
        for item in self.patches:
            item.start()
        self.addCleanup(lambda: [item.stop() for item in self.patches])

    def run_main(self, check_side_effect, send_return=True, select_result=None):
        exchange = FakeExchange()
        selected = select_result or (exchange, 'bingx')
        check_kwargs = (
            {'side_effect': check_side_effect} if check_side_effect is not None else {'return_value': None}
        )
        with patch.object(crypto_bot, 'select_exchange', return_value=selected), \
                patch.object(crypto_bot, 'check_strategy', **check_kwargs), \
                patch.object(crypto_bot, 'send_telegram_message', return_value=send_return) as sender:
            code = crypto_bot.main()
        return code, sender

    def test_all_checks_failed_reports_error_instead_of_no_setups_and_exits_1(self):
        code, sender = self.run_main(RuntimeError('451 restricted location'))
        self.assertEqual(code, 1)
        sender.assert_called_once()
        message = sender.call_args.args[0]
        self.assertNotIn('Капитал сохранён', message)
        self.assertIn('Не удалось', message)
        self.assertIn('451', message)

    def test_no_signals_sends_wait_message_and_exits_0(self):
        code, sender = self.run_main(None)
        self.assertEqual(code, 0)
        message = sender.call_args.args[0]
        self.assertIn('Рынок не даёт setups', message)

    def test_partial_errors_are_reported_and_exit_1(self):
        def side_effect(symbol, exchange):
            if symbol == crypto_bot.SYMBOLS[0]:
                raise RuntimeError('temporary error')
            return None

        code, sender = self.run_main(side_effect)
        self.assertEqual(code, 1)
        message = sender.call_args.args[0]
        self.assertIn(crypto_bot.SYMBOLS[0], message)
        self.assertIn('Не удалось проверить', message)
        self.assertNotIn('Капитал сохранён', message)

    def test_signal_message_contains_formatted_price_and_exchange(self):
        def side_effect(symbol, exchange):
            if symbol == crypto_bot.SYMBOLS[0]:
                return '✅ <b>PASS</b>: <code>SOL/USDT</code>\n💰 Цена: <code>149.0000</code>'
            return None

        code, sender = self.run_main(side_effect)
        self.assertEqual(code, 0)
        message = sender.call_args.args[0]
        self.assertIn('SOL/USDT', message)
        self.assertIn('BingX', message)
        self.assertIn('Проверьте график на BingX', message)

    def test_fallback_source_message_asks_to_verify_bingx_chart(self):
        message = crypto_bot.build_signal_message(['signal'], [], 'mexc')
        self.assertIn('MEXC', message)
        self.assertIn('сверьте график на BingX', message)
        self.assertNotIn('Проверьте график на BingX перед входом', message)

    def test_exchange_unavailable_reports_error_and_exits_1(self):
        with patch.object(crypto_bot, 'select_exchange', side_effect=RuntimeError('нет связи')), \
                patch.object(crypto_bot, 'send_telegram_message', return_value=True) as sender:
            code = crypto_bot.main()
        self.assertEqual(code, 1)
        message = sender.call_args.args[0]
        self.assertIn('Не удалось', message)
        self.assertIn('нет связи', message)

    def test_telegram_failure_exits_1(self):
        code, _ = self.run_main(None, send_return=False)
        self.assertEqual(code, 1)

    def test_missing_secrets_raise_value_error(self):
        with patch.object(crypto_bot, 'TELEGRAM_BOT_TOKEN', None):
            with self.assertRaises(ValueError):
                crypto_bot.main()


class TelegramTest(unittest.TestCase):
    def test_missing_credentials_returns_false(self):
        with patch.object(crypto_bot, 'TELEGRAM_BOT_TOKEN', None):
            self.assertFalse(crypto_bot.send_telegram_message('test'))

    def test_success_returns_true(self):
        response = unittest.mock.Mock(status_code=200, text='ok')
        with patch.object(crypto_bot, 'TELEGRAM_BOT_TOKEN', 'token'), \
                patch.object(crypto_bot, 'TELEGRAM_CHAT_ID', 'chat'), \
                patch.object(crypto_bot.requests, 'post', return_value=response):
            self.assertTrue(crypto_bot.send_telegram_message('test'))

    def test_api_error_returns_false(self):
        response = unittest.mock.Mock(status_code=400, text='bad request')
        with patch.object(crypto_bot, 'TELEGRAM_BOT_TOKEN', 'token'), \
                patch.object(crypto_bot, 'TELEGRAM_CHAT_ID', 'chat'), \
                patch.object(crypto_bot.requests, 'post', return_value=response):
            self.assertFalse(crypto_bot.send_telegram_message('test'))


if __name__ == '__main__':
    unittest.main()
