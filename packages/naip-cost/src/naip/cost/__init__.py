"""naip-cost: the one dated price table, usage normalisation, a ledger with attribution, and a budget guard.

    from naip.cost import compute_cost, Ledger, BudgetExceeded

    compute_cost("claude-opus-5-5", resp.usage)                     # USD, cache tiers included
    ledger = Ledger(app="chief-of-staff")
    ledger.record("claude-opus-5-5", resp.usage, feature="chat", user="bryan")
    ledger.summary(group_by=["feature"])
    with ledger.budget(daily_usd=10):                               # raises BudgetExceeded at the cap
        ...
"""

from naip.cost.ledger import BudgetExceeded, BudgetGuard, Entry, Ledger
from naip.cost.pricing import MODEL_PRICES, PRICES_AS_OF, LongContextTier, ModelPrice, price_for
from naip.cost.usage import Usage, compute_cost, normalize_usage

__all__ = ["MODEL_PRICES", "PRICES_AS_OF", "BudgetExceeded", "BudgetGuard", "Entry", "Ledger", "LongContextTier",
           "ModelPrice", "Usage", "compute_cost", "normalize_usage", "price_for"]
__version__ = "0.2.0"
