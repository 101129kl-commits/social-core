"""Log-normal action-gap sampler (research §5/§6.2: fixed intervals are the
classic bot feature; mu is set so exp(mu) = median gap)."""

import math
import random


class LogNormalInterval:
    def __init__(self, median_s, sigma=0.8, seed=None, floor_s=30.0, cap_s=None):
        if median_s <= 0:
            raise ValueError("median_s must be > 0")
        if sigma <= 0:
            raise ValueError("sigma must be > 0")
        self._mu = math.log(median_s)
        self._sigma = sigma
        self._floor = floor_s
        self._cap = cap_s
        self._rng = random.Random(seed)

    @property
    def median(self):
        return math.exp(self._mu)

    def sample(self):
        v = self._rng.lognormvariate(self._mu, self._sigma)
        if v < self._floor:
            v = self._floor
        if self._cap is not None and v > self._cap:
            v = self._cap
        return v
