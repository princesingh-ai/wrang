"""Deterministic campaign message builder; commit 13 layers P4 LLM drafting on top."""

from datetime import date, timedelta

from mcp_servers.common.money import to_rupees


def format_rupees(paise: int) -> str:
    rupees = to_rupees(paise)
    if isinstance(rupees, int):
        return str(rupees)
    return f"{rupees:.2f}"


def build_message(
    *,
    business_name: str,
    shop_name: str,
    language_pref: str,
    invoice_nos: list[str],
    original_paise: int,
    discount_paise: int,
    payable_paise: int,
    deadline_days: int,
    link: str | None = None,
    today: date | None = None,
) -> str:
    today = today or date.today()
    deadline = (today + timedelta(days=deadline_days)).isoformat()
    invoices = ", ".join(invoice_nos)
    orig = format_rupees(original_paise)
    disc = format_rupees(discount_paise)
    payable = format_rupees(payable_paise)
    link_line = link or "(payment link)"
    if language_pref == "en":
        lines = [
            f"Hello {shop_name},",
            f"{business_name}: invoices {invoices} total Rs.{orig}, due {deadline}.",
        ]
        if discount_paise > 0:
            lines.append(
                f"Pay now: Original Rs.{orig} - Discount Rs.{disc} = Payable Rs.{payable}."
            )
        else:
            lines.append(f"Please pay Rs.{payable} by {deadline}.")
        lines.append(f"Pay here: {link_line}")
        lines.append("Koi sawal ho to reply karein.")
        return "\n".join(lines)
    lines = [
        f"Namaste {shop_name} ji,",
        f"{business_name} se reminder: invoice {invoices} ka total Rs.{orig}, deadline {deadline}.",
    ]
    if discount_paise > 0:
        lines.append(
            f"Aaj pay karein: Original Rs.{orig} - Discount Rs.{disc} = Payable Rs.{payable}."
        )
    else:
        lines.append(f"Kripya Rs.{payable} payment {deadline} tak karein.")
    lines.append(f"Payment link: {link_line}")
    lines.append("Koi sawal ho to reply karein.")
    return "\n".join(lines)
