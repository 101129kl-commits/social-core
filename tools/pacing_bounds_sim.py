"""What bounds can a pacing check actually carry?

M0.2 (7) moved the statistical claim about send gaps out of the acceptance
test (n ~= 19 wall-clock gaps, where `CV > 0.5` passes ~62% of the time) into
`tests/test_pacing_distribution.py`, where n = 20000. The numbers quoted in
those two files came from this script; run it to see the arithmetic instead of
trusting a comment. Deliberately outside the test suite: it is a measuring
device, not a check, and it takes ~10 s to price four bounds over 20k trials.
"""

import math
import random
import statistics


def cv(xs):
    m = sum(xs) / len(xs)
    if m <= 0:
        return 0.0
    var = sum((x - m) ** 2 for x in xs) / len(xs)
    return math.sqrt(var) / m


def draws(n, median, sigma, floor, rng):
    mu = math.log(median)
    out = []
    for _ in range(n):
        v = rng.lognormvariate(mu, sigma)
        out.append(floor if v < floor else v)
    return out


TRIALS = 20000
rng = random.Random(7)


def report(name, n, median, sigma, floor, transform=None):
    hit = {"cv05": 0, "cv02": 0, "ratio": 0, "distinct": 0, "floor": 0}
    cvs = []
    for _ in range(TRIALS):
        g = draws(n, median, sigma, floor, rng)
        if transform:
            g = [transform(x) for x in g]
        c = cv(g)
        cvs.append(c)
        hit["cv05"] += c > 0.5
        hit["cv02"] += c > 0.2
        hit["ratio"] += max(g) >= 2.0 * min(g)
        hit["distinct"] += len({round(x, 6) for x in g}) >= 3
        hit["floor"] += min(g) >= floor - 1e-12
    cvs.sort()
    print(f"{name} n={n} median={median} sigma={sigma} floor={floor} "
          f"trials={TRIALS}")
    for k, v in hit.items():
        print(f"   {k:8s} {100.0 * v / TRIALS:6.2f}%")
    print(f"   CV pct5={cvs[int(0.05 * TRIALS)]:.3f} "
          f"p50={cvs[TRIALS // 2]:.3f} pct95={cvs[int(0.95 * TRIALS)]:.3f}")


def realized_mix(x):
    """A send leaves on the first round whose >=1 s advance cleared the gate."""
    return 1.07 if x < 0.75 else x + 0.28


report("PLANNED (pacer clock)", 20, 0.9, 0.7, 0.05)
report("PLANNED (pacer clock)", 19, 0.9, 0.7, 0.05)
report("REALIZED (advance-quantised)", 20, 0.9, 0.7, 0.05,
       transform=realized_mix)
report("SCHEDULING-TEST n=5", 5, 900.0, 0.7, 60.0)

# how much the floor actually bites, and the n=20000 sample statistics
for med, sig, fl in ((0.9, 0.7, 0.05), (0.9, 0.7, 0.45), (1500.0, 0.9, 120.0)):
    s = draws(20000, med, sig, fl, rng)
    floored = sum(1 for v in s if abs(v - fl) < 1e-12)
    print(f"n=20000 median={med} sigma={sig} floor={fl}: "
          f"cv={cv(s):.4f} median={statistics.median(s):.4f} "
          f"min={min(s):.4f} max={max(s):.1f} floored={floored} "
          f"p(>3*median)={sum(1 for v in s if v > 3 * med) / len(s):.4f}")

# the degenerate control: one send a round, constant spacing
flat = [1.0] * 20
print(f"degenerate stream: cv={cv(flat):.3f} ratio="
      f"{max(flat) / min(flat):.2f} distinct={len(set(flat))}")
