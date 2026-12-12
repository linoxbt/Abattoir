"""Display formatting shared by the report, the narration validator and the corrected workbook."""

from __future__ import annotations


def money(v: float, currency: str = "USD") -> str:
    """-480123.4 -> "-$480,123" (whole units; the sign leads)."""
    symbol = {"USD": "$", "EUR": "€", "GBP": "£", "NGN": "₦"}.get(currency, "")
    text = f"{symbol}{abs(v):,.0f}" if symbol else f"{abs(v):,.0f} {currency}"
    return ("-" if v < 0 and round(abs(v)) != 0 else "") + text


def pct(v: float | None, digits: int = 1) -> str:
    """0.0412 -> "4.1%"."""
    return "n/a" if v is None else f"{v * 100:.{digits}f}%"


def number(v: float) -> str:
    return f"{v:,.2f}" if abs(v) < 100 and v != int(v) else f"{v:,.0f}"


def value(v, unit: str = "currency", currency: str = "USD") -> str:
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return str(v)
    if unit == "percent":
        return pct(v)
    if unit == "currency":
        return money(v, currency)
    return number(v)
