"""Fail-closed practice-only trade authorization and exposure accounting.

Not a replacement for broker-side margin controls or reconciliation.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import math
import os

PAIRS = frozenset({'EUR_USD','GBP_USD','USD_JPY','AUD_USD','USD_CAD','USD_CHF','NZD_USD'})

@dataclass(frozen=True)
class Limits:
    max_risk_fraction: float = 0.0025
    max_total_risk_fraction: float = 0.01
    max_daily_loss_fraction: float = 0.02
    max_drawdown_fraction: float = 0.05
    max_quote_age_seconds: float = 10.0
    max_spread_to_stop: float = 0.20
    max_units: int = 10000

@dataclass(frozen=True)
class Proposal:
    instrument: str
    side: int
    expected_net_quote_per_unit: float
    stop_distance: float
    bid: float
    ask: float
    quote_time: datetime
    event_id: str

@dataclass(frozen=True)
class AccountState:
    nav: float
    starting_day_nav: float
    peak_nav: float
    open_risk_account_currency: float
    account_currency_per_quote_currency: float
    reconciled: bool

@dataclass(frozen=True)
class Authorization:
    allowed: bool
    reason: str
    units: int = 0


def authorize(proposal: Proposal, account: AccountState, *, now=None, limits=Limits(), practice_enabled=False):
    """Requires explicit practice opt-in; never submits or authorizes live orders."""
    if not practice_enabled:
        return Authorization(False, 'PRACTICE_ORDERS_DISABLED')
    if not account.reconciled:
        return Authorization(False, 'UNRECONCILED_ACCOUNT')
    if proposal.instrument not in PAIRS or proposal.side not in (-1, 1) or not proposal.event_id:
        return Authorization(False, 'INVALID_PROPOSAL')
    if proposal.quote_time.tzinfo is None:
        return Authorization(False, 'NAIVE_QUOTE_TIMESTAMP')
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        return Authorization(False, 'NAIVE_CLOCK')
    vals = (account.nav, account.starting_day_nav, account.peak_nav, account.open_risk_account_currency,
            account.account_currency_per_quote_currency, proposal.expected_net_quote_per_unit,
            proposal.stop_distance, proposal.bid, proposal.ask)
    if not all(math.isfinite(x) for x in vals):
        return Authorization(False, 'NONFINITE_VALUE')
    if min(account.nav, account.starting_day_nav, account.peak_nav, account.account_currency_per_quote_currency,
           proposal.stop_distance, proposal.bid, proposal.ask) <= 0 or account.open_risk_account_currency < 0:
        return Authorization(False, 'INVALID_ACCOUNT_OR_QUOTE')
    if proposal.ask < proposal.bid:
        return Authorization(False, 'CROSSED_QUOTE')
    age = (now - proposal.quote_time).total_seconds()
    if age < -1 or age > limits.max_quote_age_seconds:
        return Authorization(False, 'STALE_OR_FUTURE_QUOTE')
    if proposal.expected_net_quote_per_unit <= 0:
        return Authorization(False, 'NONPOSITIVE_EXPECTED_VALUE')
    if (proposal.ask-proposal.bid)/proposal.stop_distance > limits.max_spread_to_stop:
        return Authorization(False, 'SPREAD_TOO_WIDE')
    if (account.starting_day_nav-account.nav)/account.starting_day_nav >= limits.max_daily_loss_fraction:
        return Authorization(False, 'DAILY_LOSS_LIMIT')
    if (account.peak_nav-account.nav)/account.peak_nav >= limits.max_drawdown_fraction:
        return Authorization(False, 'DRAWDOWN_LIMIT')
    per_unit_risk = proposal.stop_distance * account.account_currency_per_quote_currency
    budget = min(account.nav * limits.max_risk_fraction,
                 account.nav * limits.max_total_risk_fraction-account.open_risk_account_currency)
    units = min(limits.max_units, math.floor(max(0, budget)/per_unit_risk))
    if units < 1:
        return Authorization(False, 'NO_RISK_CAPACITY')
    return Authorization(True, 'PRACTICE_RISK_GATE_PASSED', units)


def environment_allows_practice():
    return os.getenv('OANDA_ENVIRONMENT') == 'practice' and os.getenv('OANDA_PAPER_ORDERS_ENABLED') == '1' and os.getenv('OANDA_LIVE_TRADING_ENABLED','false').lower() not in ('1','true','yes')
