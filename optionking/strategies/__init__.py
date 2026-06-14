from strategies.strategy1_orb import ORBStrategy
from strategies.strategy2_vwap import VWAPReclaimStrategy
from strategies.strategy3_first_hour import FirstHourBreakoutStrategy
from strategies.strategy10_scalp import ScalpStrategy

ALL_STRATEGIES = [
    ORBStrategy(),
    VWAPReclaimStrategy(),
    FirstHourBreakoutStrategy(),
    ScalpStrategy(),
]
