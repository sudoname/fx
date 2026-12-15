"""Completed OANDA practice candles and causal FX forecasts."""

from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import json, math, statistics, logging
from oracle_fx import signal
from mean_reversion_research import signals

NY = ZoneInfo("America/New_York")
LONDON = ZoneInfo("Europe/London")
MODELS = ("logistic", "mlp", "hist", "lightgbm")
NAMES = (
    "breakout",
    "reversal",
    "williams",
    "triple",
    "combined",
    "momentum",
    "fade",
    *MODELS,
    "pullback",
    "orb",
    "vwap",
    "reclaim",
)
EXITS = ("15", "30", "60", "ema", "sma", "2R", "3R", "atr", "low10", "native")


def pip(pair):
    return 0.01 if pair.endswith("JPY") else 0.0001


@dataclass(frozen=True)
class Candle:
    t: int
    bo: float
    bh: float
    bl: float
    bc: float
    ao: float
    ah: float
    al: float
    ac: float
    volume: int

    def __post_init__(self):
        if self.t % 60 or self.volume < 0:
            raise ValueError("bad minute")
        for o, h, l, c in [
            (self.bo, self.bh, self.bl, self.bc),
            (self.ao, self.ah, self.al, self.ac),
        ]:
            if not 0 < l <= min(o, c) <= max(o, c) <= h < math.inf:
                raise ValueError("invalid OHLC")
        if any(
            a < b
            for a, b in zip(
                (self.ao, self.ah, self.al, self.ac),
                (self.bo, self.bh, self.bl, self.bc),
            )
        ):
            raise ValueError("crossed")

    @property
    def mid(self):
        return (self.bc + self.ac) / 2

    @property
    def high(self):
        return (self.bh + self.ah) / 2

    @property
    def low(self):
        return (self.bl + self.al) / 2

    @property
    def time(self):
        return datetime.fromtimestamp(self.t, timezone.utc)

    def record(self):
        return asdict(self)


def candles(client, pair, now):
    _, meta = client.candles(
        pair,
        datetime.fromtimestamp(now - 480 * 60, timezone.utc).isoformat(),
        datetime.fromtimestamp(now, timezone.utc).isoformat(),
    )
    import hashlib

    if hashlib.sha256(meta["raw"].encode()).hexdigest() != meta["sha256"]:
        raise ValueError("checksum")
    rows = []
    for c in json.loads(meta["raw"])["candles"]:
        if not c["complete"]:
            continue
        t = int(datetime.fromisoformat(c["time"].replace("Z", "+00:00")).timestamp())
        if t + 60 > now:
            continue
        rows.append(
            Candle(
                t,
                *(float(c[k][x]) for k in ("bid", "ask") for x in "ohlc"),
                int(c["volume"])
            )
        )
    return rows


def feature(w):
    r = [math.log(b.mid / a.mid) for a, b in zip(w, w[1:])]
    b = w[-1]
    return [
        r[-1],
        sum(r[-5:]),
        sum(r[-15:]),
        statistics.pstdev(r),
        b.mid / statistics.mean(x.mid for x in w) - 1,
        (b.ac - b.bc) / b.mid,
    ]


def fit(rows):
    import numpy as np
    from sklearn.linear_model import LogisticRegression
    from sklearn.neural_network import MLPClassifier
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from threadpoolctl import threadpool_limits

    models = {
        "logistic": LogisticRegression(max_iter=1000),
        "mlp": MLPClassifier(
            hidden_layer_sizes=(32, 16), random_state=42, max_iter=300
        ),
        "hist": HistGradientBoostingClassifier(random_state=42),
    }
    try:
        from lightgbm import LGBMClassifier

        models["lightgbm"] = LGBMClassifier(random_state=42, n_jobs=1, verbosity=-1)
    except ImportError:
        pass
    X = []
    y = []
    for i in range(30, len(rows) - 15):
        if rows[i + 15].t - rows[i - 30].t != 45 * 60:
            continue
        X.append(feature(rows[i - 30 : i + 1]))
        a, b = rows[i + 1], rows[i + 15]
        y.append(int((b.bc - a.ao) / a.ao > (a.bo - b.ac) / a.bo))
    if len(set(y)) < 2:
        return {}
    with threadpool_limits(1):
        fitted = {}
        for k, model in models.items():
            try:
                fitted[k] = make_pipeline(StandardScaler(), model).fit(
                    np.asarray(X), np.asarray(y, dtype=np.int32)
                )
            except (OSError, ValueError, RuntimeError) as exc:
                logging.warning("Model %s unavailable (%s)", k, type(exc).__name__)
        return fitted


def directions(w, pair, models):
    b = w[-1]
    c = b.mid
    prev = w[-2].mid
    vals = [x.mid for x in w]
    highs = [x.high for x in w]
    lows = [x.low for x in w]
    f = signals(highs, lows, vals)
    out = dict.fromkeys(NAMES, 0)
    for k in ("breakout", "reversal"):
        out[k] = signal(w, k)
    for k in ("williams", "triple"):
        out[k] = int(f[k + "_entry"])
    out["combined"] = out["williams"] * out["triple"]
    out["momentum"] = int(c > vals[-16]) - int(c < vals[-16])
    out["fade"] = -out["momentum"]
    ema = statistics.mean(vals[:20])
    for v in vals[20:]:
        old = ema
        ema += (v - ema) * 2 / 21
    sma = statistics.mean(vals[-50:])
    slow = statistics.mean(vals[-200:])
    out["pullback"] = int(
        sma > slow and b.low <= ema < c and ema > old and c > (b.bo + b.ao) / 2
    ) - int(sma < slow and b.high >= ema > c and ema < old and c < (b.bo + b.ao) / 2)
    hi = max(highs[-21:-1])
    lo = min(lows[-21:-1])
    out["reclaim"] = int(b.low < lo < c) - int(b.high > hi > c)

    def vw(bars):
        vol = sum(x.volume for x in bars)
        return sum(x.mid * x.volume for x in bars) / vol if vol else None

    v, u = vw(w[-60:]), vw(w[-61:-1])
    if v and u:
        out["vwap"] = int(prev <= u and c > v) - int(prev >= u and c < v)
    for zone in (NY, LONDON):
        local = b.time.astimezone(zone)
        if local.hour == 8 and local.minute >= 15:
            start = len(w) - 1 - local.minute
            opening = w[start : start + 15]
            out["orb"] = int(prev <= max(x.high for x in opening) < c) - int(
                prev >= min(x.low for x in opening) > c
            )
    probs = {}
    if models:
        from threadpoolctl import threadpool_limits

        with threadpool_limits(1):
            for k, model in models.items():
                try:
                    p = float(model.predict_proba([feature(w[-31:])])[0, 1])
                    if not 0 <= p <= 1:
                        raise ValueError("bad probability")
                except (OSError, ValueError, RuntimeError) as exc:
                    logging.warning("Model %s abstained (%s)", k, type(exc).__name__)
                    continue
                probs[k] = p
                out[k] = int(p >= 0.55) - int(p <= 0.45)
    tr = [
        max(x.high - x.low, abs(x.high - a.mid), abs(x.low - a.mid))
        for a, x in zip(w, w[1:])
    ]
    atr = statistics.mean(tr[:14])
    for x in tr[14:]:
        atr = (13 * atr + x) / 14
    sigma = statistics.pstdev(
        abs(a - d) for a, d in zip(vals[-60:], vals[-59:])
    ) * math.sqrt(15)
    risk = max(5 * pip(pair), 3 * sigma)
    native = {k: f[k + "_exit"] for k in ("williams", "triple")}
    native["combined"] = any(native.values())
    return out, dict(
        ema=ema,
        sma=sma,
        atr=atr,
        risk=risk,
        ev=0.1 * risk - (b.ac - b.bc) - 0.5 * pip(pair),
        native=native,
        probs=probs,
        low10=min(lows[-10:]),
        high10=max(highs[-10:]),
        regime="floor" if risk == 5 * pip(pair) else "volatile",
        session=(
            "London"
            if 8 <= b.time.astimezone(LONDON).hour < 16
            else "New York" if 8 <= b.time.astimezone(NY).hour < 17 else "other"
        ),
    )
