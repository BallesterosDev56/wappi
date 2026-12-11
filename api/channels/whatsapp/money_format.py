# Formats an integer amount with Colombian thousands dots, like "$45.900".
def format_money(amount: int, currency: str) -> str:
    return f"${amount:,}".replace(",", ".")
