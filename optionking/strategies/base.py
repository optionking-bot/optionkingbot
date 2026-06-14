from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class TradeSignal:
    instrument:      str          # "NIFTY" or "BANKNIFTY"
    option_type:     str          # "CE" or "PE"
    strike_offset:   int          # 0=ATM, 1=1-strike ITM, -1=1-strike OTM
    strategy_name:   str
    sl_pct:          float        # stop loss as % of premium
    target_pct:      Optional[float]    # None = use trailing exit
    force_exit_time: str          # "15:00"
    t1_book_pct:     float = 50.0 # % of position to close at T1
    notes:           str = ""


@dataclass
class IronFlySignal:
    """Used only by Strategy 4."""
    instrument:      str
    atm_strike:      float
    wing_points:     int
    strategy_name:   str = "S4_IRON_FLY"
    profit_target_pct: float = 50.0
    force_exit_time: str = "14:30"


class BaseStrategy(ABC):
    name: str = "base"

    def is_active_time(self) -> bool:
        """Override in each strategy to enforce time windows."""
        return True

    @abstractmethod
    def check_preconditions(self, instrument: str) -> tuple[bool, str]:
        """
        Returns (can_trade, reason_if_not).
        Called once per evaluation cycle before get_signal.
        """

    @abstractmethod
    def get_signal(self, instrument: str) -> Optional[TradeSignal | IronFlySignal]:
        """Returns a signal if all conditions are met, else None."""
