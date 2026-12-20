from datetime import date

import pytest

from trbot_core.calendar_b3 import contract_code, expiries, wdo_expiry, win_expiry


@pytest.mark.parametrize(
    "year,month,expected",
    [
        (2025, 2, date(2025, 2, 12)),  # 15 é sábado -> quarta 12
        (2025, 4, date(2025, 4, 16)),  # 15 é terça -> quarta 16
        (2025, 10, date(2025, 10, 15)),  # 15 é quarta
        (2026, 12, date(2026, 12, 16)),  # 15 é terça
        (2025, 6, date(2025, 6, 18)),  # 15 é domingo -> quarta 18
    ],
)
def test_win_expiry_quarta_mais_proxima_do_15(year, month, expected):
    assert win_expiry(year, month) == expected
    assert expected.weekday() == 2


def test_win_rejects_odd_month():
    with pytest.raises(ValueError):
        win_expiry(2025, 3)


def test_wdo_expiry_first_business_day():
    assert wdo_expiry(2025, 3) == date(2025, 3, 3)  # 1/3/2025 é sábado
    assert wdo_expiry(2025, 4) == date(2025, 4, 1)


def test_contract_code_and_listing():
    assert contract_code("WIN", 2026, 12) == "WINZ26"
    assert contract_code("WDO", 2027, 1) == "WDOF27"
    win = expiries("WIN", date(2025, 1, 1), date(2025, 12, 31))
    assert [c for c, _ in win] == ["WING25", "WINJ25", "WINM25", "WINQ25", "WINV25", "WINZ25"]
    assert len(expiries("WDO", date(2025, 1, 1), date(2025, 12, 31))) == 12
