# --- CONSTANTS ----------------------------------------------------------------

MAX_AMOUNT = 10_000_000
ONE_MILLION = 1_000_000
ONE_THOUSAND = 1000
ONE_HUNDRED = 100
FIRST_COMPOUND_TENS = 30

UNITS = (
    "",
    "un",
    "dos",
    "tres",
    "cuatro",
    "cinco",
    "seis",
    "siete",
    "ocho",
    "nueve",
    "diez",
    "once",
    "doce",
    "trece",
    "catorce",
    "quince",
    "dieciséis",
    "diecisiete",
    "dieciocho",
    "diecinueve",
    "veinte",
    "veintiún",
    "veintidós",
    "veintitrés",
    "veinticuatro",
    "veinticinco",
    "veintiséis",
    "veintisiete",
    "veintiocho",
    "veintinueve",
)
TENS = (
    "",
    "",
    "",
    "treinta",
    "cuarenta",
    "cincuenta",
    "sesenta",
    "setenta",
    "ochenta",
    "noventa",
)
HUNDREDS = (
    "",
    "ciento",
    "doscientos",
    "trescientos",
    "cuatrocientos",
    "quinientos",
    "seiscientos",
    "setecientos",
    "ochocientos",
    "novecientos",
)


# --- HELPERS ------------------------------------------------------------------


# Spells 1..999 as it is said before "mil" or "pesos" (apocopated "un", "veintiún").
def _below_thousand(number: int) -> str:
    if number == ONE_HUNDRED:
        return "cien"
    hundreds, rest = divmod(number, ONE_HUNDRED)
    words = [HUNDREDS[hundreds]] if hundreds else []
    if rest < FIRST_COMPOUND_TENS:
        words.append(UNITS[rest])
    else:
        tens, unit = divmod(rest, 10)
        words.append(TENS[tens] + (f" y {UNITS[unit]}" if unit else ""))
    return " ".join(word for word in words if word)


# Spells the millions part: "un millón" or "dos millones".
def _millions_words(millions: int) -> str:
    if millions == 1:
        return "un millón"
    return f"{_below_thousand(millions)} millones"


# Spells the thousands part: "mil" or "cuarenta y dos mil".
def _thousands_words(thousands: int) -> str:
    if thousands == 1:
        return "mil"
    return f"{_below_thousand(thousands)} mil"


# --- MAIN ---------------------------------------------------------------------


# Spells a whole peso amount (0..10.000.000) in Spanish so the voice agent can say a total.
def amount_in_spanish_words(amount: int) -> str:
    # 1. Refuse anything that is not a plain int, so a float never gets rounded into a wrong total.
    if isinstance(amount, bool) or not isinstance(amount, int):
        raise TypeError(f"amount must be an int, got {type(amount).__name__}")
    # 2. Refuse out-of-range values instead of saying a wrong amount out loud.
    if not 0 <= amount <= MAX_AMOUNT:
        raise ValueError(f"amount must be between 0 and {MAX_AMOUNT}, got {amount}")
    if amount == 0:
        return "cero pesos"
    # 3. Split into millions, thousands and units, and spell each non-empty group.
    millions, rest = divmod(amount, ONE_MILLION)
    thousands, units = divmod(rest, ONE_THOUSAND)
    words = []
    if millions:
        words.append(_millions_words(millions))
    if thousands:
        words.append(_thousands_words(thousands))
    if units:
        words.append(_below_thousand(units))
    # 4. Only an exact million count takes "de pesos"; only 1 is singular.
    currency = "peso" if amount == 1 else "pesos"
    joiner = " de " if millions and not rest else " "
    return " ".join(words) + joiner + currency
