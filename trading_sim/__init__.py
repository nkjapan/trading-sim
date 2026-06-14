"""Trading simulator package.

SAFETY NOTICE: This package is a simulation-only tool. It never imports,
connects to, or sends orders to any external brokerage or live trading API.
Paper trading persists only virtual account state to local JSON files.
"""

__all__ = [
    "data",
    "strategy",
    "engine",
    "metrics",
]

__version__ = "0.1.0"
