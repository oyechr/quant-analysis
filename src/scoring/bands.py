"""
Score Bands

The composite score falls into one of five bands. The names describe the
score, not an action: a 14-year backtest on the S&P 500 as it was (Phase 8,
`quant backtest sp500 --fundamentals`) found that neither the score nor its
bands predicted the next month's or year's return. A band is a summary of
quality, price and risk as the scorer measures them.

Until 2026-11 the bands were called Strong Buy, Buy, Hold, Sell and Strong
Sell. The score history and the journal still hold rows with those names;
`band_name` reads them as the new ones.
"""

STRONG = "Strong"
SOUND = "Sound"
MIXED = "Mixed"
WEAK = "Weak"
POOR = "Poor"

BANDS = (STRONG, SOUND, MIXED, WEAK, POOR)  # best first
HIGH_BANDS = (STRONG, SOUND)
LOW_BANDS = (WEAK, POOR)

_LEGACY = {
    "Strong Buy": STRONG,
    "Buy": SOUND,
    "Hold": MIXED,
    "Sell": WEAK,
    "Strong Sell": POOR,
}

# Said once wherever a band or a score-driven action is shown
BAND_NOTE = (
    "The score and its band summarize quality, price and risk as the scorer "
    "measures them. They are not a forecast: the backtest found no link to "
    "later returns."
)


# Under a Kelly fraction: it treats the past period's returns as the expected ones
KELLY_NOTE = (
    "This assumes the past period's daily win rate and payoff will continue, which "
    "nothing here supports. It describes the past, not a position size: `quant review` "
    "sizes holdings by risk."
)


def band_name(value: str | None) -> str | None:
    """A band name, with the pre-2026-11 names (Buy, Hold, ...) read as today's."""
    if value is None:
        return None
    return _LEGACY.get(value, value)
