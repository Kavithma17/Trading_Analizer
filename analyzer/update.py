"""Update the data, check it, then run the backtest, with the data locked throughout.

python -m analyzer.update
"""
from . import backtest, check, data
from .lock import Busy, data_lock


def main():
    try:
        with data_lock():
            data.main()
            check.main()  # stops here if the check fails
            backtest.main()
    except Busy as e:
        raise SystemExit(str(e))


if __name__ == "__main__":
    main()
