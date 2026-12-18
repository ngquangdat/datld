from .metrics import summarize, trade_stats
from .report import write_report
from .research import compare, trap_study, variants
from .runner import Backtester, BacktestResult, Trade

__all__ = ["BacktestResult", "Backtester", "Trade", "compare", "summarize", "trade_stats", "trap_study",
           "variants", "write_report"]
