"""Integer-paise money helpers. Money is always computed here, never by an LLM."""


def to_paise(rupees: int | float | str) -> int:
    return int(round(float(rupees) * 100))


def to_rupees(paise: int) -> int | float:
    if paise % 100 == 0:
        return paise // 100
    return round(paise / 100, 2)
