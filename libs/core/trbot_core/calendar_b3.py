"""Vencimentos dos contratos futuros da B3 usados na marcação de rolagem.

Regras (sem feriados; um vencimento que caia em feriado fica no próximo dia útil,
o que este módulo não sabe, então trate as datas como aproximadas):
- WIN: vence na quarta-feira mais próxima do dia 15 dos meses pares.
- WDO: vence no primeiro dia útil do mês, todo mês.
"""

from datetime import date, timedelta

# Letras de vencimento da B3 (jan..dez)
MONTH_CODES = "FGHJKMNQUVXZ"


def win_expiry(year: int, month: int) -> date:
    if month % 2:
        raise ValueError("WIN vence apenas em meses pares")
    d15 = date(year, month, 15)
    # quarta-feira = 2; escolhe a quarta mais próxima do dia 15
    delta = (2 - d15.weekday()) % 7
    if delta > 3:
        delta -= 7
    return d15 + timedelta(days=delta)


def wdo_expiry(year: int, month: int) -> date:
    d = date(year, month, 1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def contract_code(root: str, year: int, month: int) -> str:
    return f"{root}{MONTH_CODES[month - 1]}{year % 100:02d}"


def expiries(root: str, start: date, end: date) -> list[tuple[str, date]]:
    """Lista (código, data de vencimento) entre start e end, inclusive."""
    out = []
    y, m = start.year, start.month
    while date(y, m, 1) <= end:
        if root == "WIN" and m % 2 == 0:
            exp = win_expiry(y, m)
        elif root == "WDO":
            exp = wdo_expiry(y, m)
        else:
            exp = None
        if exp and start <= exp <= end:
            out.append((contract_code(root, y, m), exp))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out
