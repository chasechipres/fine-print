"""Technical indicators over plain lists of prices, oldest first (used by market.technicals and market.trend)."""

def ema(values: list[float], period: int) -> list[float]:
    """Exponential moving average of `values`, one value per input, seeded with the first value."""
    k = 2 / (period + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def rsi(closes: list[float], period: int = 14) -> float:
    """Relative strength index over the last `period` changes in `closes` (simple averages; 100 when nothing fell)."""
    gains, losses = 0.0, 0.0
    for prev, cur in zip(closes[-period - 1 : -1], closes[-period:]):
        change = cur - prev
        gains += max(change, 0)
        losses += max(-change, 0)
    if losses == 0:
        return 100.0
    rs = gains / losses
    return 100 - 100 / (1 + rs)


def atr(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> float:
    """Average true range over the last `period` bars: the mean of each bar's largest range, gaps from the prior close
    included."""
    trs = [
        max(h - l, abs(h - pc), abs(l - pc))
        for h, l, pc in zip(highs[-period:], lows[-period:], closes[-period - 1 : -1])
    ]
    return sum(trs) / len(trs)


def dmi(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> dict:
    """Wilder's directional movement over the bars: ADX (trend strength, 0-100, direction-blind; 25 and up is the
    usual "trending" line), +DI and -DI (which way). Wilder smoothing: the first `period` values summed, then each
    new one added after dropping 1/period; ADX starts as the mean of the first `period` DX values. Needs at least
    2 * period + 1 bars; raises ValueError with fewer."""
    n = len(closes)
    if n < 2 * period + 1 or len(highs) != n or len(lows) != n:
        raise ValueError(f"dmi needs {2 * period + 1} bars of high, low and close (got {n})")
    trs, pdms, mdms = [], [], []
    for i in range(1, n):
        up, down = highs[i] - highs[i - 1], lows[i - 1] - lows[i]
        pdms.append(up if up > down and up > 0 else 0.0)
        mdms.append(down if down > up and down > 0 else 0.0)
        trs.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])))

    def smooth(xs):
        s = sum(xs[:period])
        out = [s]
        for x in xs[period:]:
            s = s - s / period + x
            out.append(s)
        return out

    dxs, pdi, mdi = [], 0.0, 0.0
    for tr, p, m in zip(smooth(trs), smooth(pdms), smooth(mdms)):
        pdi, mdi = (100 * p / tr, 100 * m / tr) if tr else (0.0, 0.0)
        dxs.append(100 * abs(pdi - mdi) / (pdi + mdi) if pdi + mdi else 0.0)
    adx = sum(dxs[:period]) / period
    for dx in dxs[period:]:
        adx = (adx * (period - 1) + dx) / period
    return {"adx": adx, "plus_di": pdi, "minus_di": mdi}
