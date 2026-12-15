"""Stable display names and execution priority shared by service, API and dashboard."""

VERSION = "gold-staged-1"
CARDS = (
    (
        "continuation",
        "Breakout and jump",
        "Look for sustained pressure or a signed jump, then wait for a closing break.",
        ("A", "A+", "B"),
    ),
    ("pullback", "Pullback restart", "An older trend returns after a three-minute counter-move.", ("C",)),
    ("reversal", "Failed-break reversal", "Watch a sweep of a recent extreme and a closing reclaim.", ("D",)),
    (
        "wick",
        "Wick and tick pressure",
        "A persistent tick-count tilt precedes a close through two wicks.",
        ("E", "F"),
    ),
    (
        "box",
        "Consolidation and fakeout",
        "Freeze a six-minute $3–$4 box. Track the first break, a retest and a return inside.",
        ("G", "H", "X"),
    ),
)
RULES = {
    "A": (
        "Pressure breakout",
        "Use 5m activity and distance pressure, 3m counts and 15m direction. Close, then stay beyond the frozen five-bar extreme.",
    ),
    "A+": (
        "Refined pressure breakout",
        "Pass A, close in the directional outer quarter and align 3m run strength. A failed refinement consumes the confirmation.",
    ),
    "B": (
        "Jump follow-through",
        "A signed half-dollar quote jump arms a watch. Distance and runs confirm beyond its close.",
    ),
    "C": (
        "Pullback restart",
        "Use the older ten-bar trend and a recent opposing three-bar move. Confirm acceleration and distance through the watch midpoint.",
    ),
    "D": (
        "Failed-break reversal",
        "Pierce a previous five-bar extreme, then reclaim it with acceleration, tick count and run agreement.",
    ),
    "E": (
        "Wick breakout",
        "Keep 15m tick tilt and activity. Confirm prior close direction, a body up to $3 and a close through both wicks.",
    ),
    "F": ("Count tilt only", "Diagnostic. A fresh 15m count tilt must survive the following bar."),
    "G": (
        "Box breakout retest",
        "A later candle revisits the edge within $0.25 and still closes outside. A closing return cancels continuation.",
    ),
    "H": (
        "Box failure fade",
        "After the first closing break, trade the opposite side if price closes and stays back strictly inside the box.",
    ),
    "X": (
        "First outside close",
        "Diagnostic. Track the first closing break and recheck price outside at the decision quote.",
    ),
}
PRIORITY = ("G", "H", "E", "D", "C", "A+", "A", "B")
SIDES = ("BUY", "SELL")
MINUTE = 60_000


# These thresholds remain visible even before the feed has warmed up.
RULE_TEXT = {
    "A": (
        "RV5 ≥ 0.040%, 5m pressure ≥ +0.015 BUY or ≤ −0.015 SELL, and 3m count and 15m net move both aligned.",
        "All four still pass. Close above the watch five-bar high for BUY or below its low for SELL. Recheck the quote.",
    ),
    "A+": (
        "Same four watch conditions as A and the same frozen five-bar boundary.",
        "Pass A. The BUY close must be above 75% of its candle range and 3m run skew > 0. SELL needs below 25% and skew < 0.",
    ),
    "B": (
        "RV5 ≥ 0.040% and watch jump ≥ +$0.50 BUY or ≤ −$0.50 SELL.",
        "RV5 ≥ 0.040%, 1m distance strictly aligned, 3m run skew aligned or zero, and closing price beyond watch close.",
    ),
    "C": (
        "RV5 ≥ 0.040%, older ten-bar signed trend ≥ 0.25 in trade direction, and the last three-bar change opposes it.",
        "RV5 ≥ 0.040%, acceleration and distance imbalance strictly aligned, close through frozen watch high/low midpoint.",
    ),
    "D": (
        "RV5 ≥ 0.040%. BUY after watch low pierces previous five lows. SELL after watch high pierces previous five highs.",
        "RV5 ≥ 0.040%, acceleration and count imbalance strictly aligned, 1m run skew aligned or zero, and a closing reclaim.",
    ),
    "E": (
        "RV5 ≥ 0.040% and 15m count imbalance ≥ +0.041183 BUY or ≤ −0.045699 SELL. Freeze watch wick.",
        "Same activity and tilt, prior close change aligned, body ≤ $3. Close and quote must clear both the watch and previous wicks.",
    ),
    "F": (
        "Fresh crossing of the E 15m count band alone.",
        "Same count band on the immediately following bar. Observation only.",
    ),
    "G": (
        "Six contiguous 1m bars with total range between $3 and $4 inclusive. Freeze edges; space boxes by ≥ 10m.",
        "First outside close, then a later retest within $0.25 that closes outside. Cancel after a closing return. Quote remains outside.",
    ),
    "H": (
        "Same six-bar $3–$4 box.",
        "First outside close then a later strict close back inside. Cancel if price closes at/past the far edge first. Quote inside.",
    ),
    "X": ("Same six-bar $3–$4 box.", "First outside close and quote still outside. Observation only."),
}
