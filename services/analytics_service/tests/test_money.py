"""Юнит-тесты нормализации MONEY (ELMA365 → копейки → рубли)."""

from __future__ import annotations

import pytest

from app.domain.services.money import cents_to_rub, parse_money_cents


class TestMoney:
    """MONEY ``{"cents": N, "currency": "RUB"}``."""

    def test_money_dict_cents(self):
        """Основная форма: cents берутся как есть."""
        assert parse_money_cents({"cents": 400000000, "currency": "RUB"}) == 400000000
        assert cents_to_rub(400000000) == 4000000.0

    def test_money_dict_zero(self):
        """Нулевая сумма — это 0, а не None."""
        assert parse_money_cents({"cents": 0, "currency": "RUB"}) == 0

    def test_money_dict_missing_cents(self):
        """Объект без cents — None."""
        assert parse_money_cents({"currency": "RUB"}) is None

    def test_money_none_and_garbage(self):
        """Пустые и мусорные значения — None без исключения."""
        assert parse_money_cents(None) is None
        assert parse_money_cents("") is None
        assert parse_money_cents("abc") is None
        assert parse_money_cents(True) is None
        assert parse_money_cents([]) is None

    def test_money_number_fallback_rubles(self):
        """Число без обёртки трактуется как рубли."""
        assert parse_money_cents(123.45) == 12345
        assert parse_money_cents("1000") == 100000

    def test_money_cents_rounded(self):
        """Дробные копейки округляются до целых."""
        assert parse_money_cents({"cents": 12.5}) == 13

    @pytest.mark.parametrize("cents,expected", [(None, None), (0, 0.0), (1, 0.01), (1050, 10.5)])
    def test_cents_to_rub(self, cents, expected):
        """Перевод копеек в рубли для JSON."""
        assert cents_to_rub(cents) == expected
