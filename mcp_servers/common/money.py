"""Integer-paise money helpers. Money is always computed here, never by an LLM."""


def to_paise(rupees: int | float | str) -> int:
    return int(round(float(rupees) * 100))


def to_rupees(paise: int) -> int | float:
    if paise % 100 == 0:
        return paise // 100
    return round(paise / 100, 2)


def _inr_groups(amount: int) -> str:
    text = str(abs(amount))
    if len(text) > 3:
        head, tail = text[:-3], text[-3:]
        groups: list[str] = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        text = ",".join(groups) + "," + tail
    return ("-" if amount < 0 else "") + "₹" + text


def format_inr(value: object) -> str:
    """Full rupee format with Indian digit grouping: ₹2,67,840."""
    number = float(value or 0)
    if number.is_integer():
        return _inr_groups(int(number))
    return _inr_groups(int(number)) + f".{round(number % 1, 2) * 100:02.0f}"


def format_inr_compact(value: object) -> str:
    """Compact owner-card amount: ₹38k, ₹1.2L, ₹1.1Cr."""
    number = float(value or 0)
    sign = "-" if number < 0 else ""
    number = abs(number)
    if number >= 1_00_00_000:
        text = f"{number / 1_00_00_000:.1f}".rstrip("0").rstrip(".")
        return f"{sign}₹{text}Cr"
    if number >= 1_00_000:
        text = f"{number / 1_00_000:.1f}".rstrip("0").rstrip(".")
        return f"{sign}₹{text}L"
    if number >= 1_000:
        return f"{sign}₹{round(number / 1_000):.0f}k"
    return f"{sign}₹{round(number):.0f}"
