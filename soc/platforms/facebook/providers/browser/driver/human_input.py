"""Human-like mouse/typing behavior (research §2 layer 6: instant form fills,
zero mouse movement and dead-center clicks are the classic tells).

Pure planner functions are unit-testable without a browser; the apply_*
functions drive a Playwright page.
"""

import random


def bezier(p0, p1, p2, p3, n=24):
    """Cubic Bezier path from p0 to p3, n points (endpoints exact)."""
    out = []
    for i in range(n + 1):
        t = i / n
        mt = 1 - t
        x = (mt**3 * p0[0] + 3 * mt**2 * t * p1[0]
             + 3 * mt * t**2 * p2[0] + t**3 * p3[0])
        y = (mt**3 * p0[1] + 3 * mt**2 * t * p1[1]
             + 3 * mt * t**2 * p2[1] + t**3 * p3[1])
        out.append((x, y))
    return out


def pick_point_in(box, rng):
    """Click target inside the element, biased to the central 60%% —
    never dead-center, never the exact corner."""
    x = box["x"] + box["width"] * rng.uniform(0.20, 0.80)
    y = box["y"] + box["height"] * rng.uniform(0.25, 0.75)
    return x, y


def mouse_path(start, end, rng, steps=None):
    steps = steps or rng.randint(18, 30)
    jx, jy = rng.uniform(-0.25, 0.25), rng.uniform(-0.25, 0.25)
    c1 = (start[0] + (end[0] - start[0]) * rng.uniform(0.1, 0.4)
          + rng.uniform(-40, 40),
          start[1] + (end[1] - start[1]) * (0.3 + jx) + rng.uniform(-40, 40))
    c2 = (start[0] + (end[0] - start[0]) * rng.uniform(0.6, 0.9)
          + rng.uniform(-25, 25),
          start[1] + (end[1] - start[1]) * (0.7 + jy) + rng.uniform(-25, 25))
    return bezier(start, c1, c2, end, steps)


def type_delays(text, rng, base_ms=(45, 165)):
    """Per-character delays (ms): fast after space, slow after ,.;!?
    occasional long pause (thinking). High variance on purpose."""
    delays = []
    prev = ""
    for ch in text:
        lo, hi = base_ms
        d = rng.uniform(lo, hi)
        if prev == " " or ch == " ":
            d *= rng.uniform(0.4, 0.8)
        if ch in ",;:":
            d += rng.uniform(80, 260)
        if ch in ".!?。！？":
            d += rng.uniform(150, 500)
        if rng.random() < 0.03:
            d += rng.uniform(300, 800)  # paused to think
        delays.append(d)
        prev = ch
    return delays


def scroll_steps(rng):
    """Scroll the feed a bit before acting — bots don't browse."""
    out = []
    for _ in range(rng.randint(2, 5)):
        out.append((rng.randint(120, 620), rng.randint(250, 900)))
    return out


# ------------------------------------------------------------- apply (live) --

def apply_scroll(page, rng):
    for dy, pause in scroll_steps(rng):
        page.mouse.wheel(0, dy)
        page.wait_for_timeout(pause * rng.uniform(0.7, 1.3))


def apply_click(page, box, rng, start=None):
    """Bézier mouse travel to a non-center point in box, then click."""
    target = pick_point_in(box, rng)
    cur = start if start is not None else (
        box["x"] + rng.uniform(-200, 200), box["y"] + rng.uniform(-150, 150))
    path = mouse_path(cur, target, rng)
    for x, y in path[:-1]:
        page.mouse.move(x, y)
        page.wait_for_timeout(rng.randint(6, 22))
    page.wait_for_timeout(rng.randint(60, 220))
    page.mouse.click(target[0], target[1])
    return target


def apply_type(page, text, rng):
    for ch, delay in zip(text, type_delays(text, rng)):
        page.keyboard.type(ch)
        page.wait_for_timeout(delay)


def apply_focus_blur(page, rng):
    """Tab focus/blur churn before submitting — real users look away."""
    page.evaluate("document.body.focus()")
    page.wait_for_timeout(rng.randint(150, 600))
    page.keyboard.press("Tab")
    page.wait_for_timeout(rng.randint(80, 350))
    page.keyboard.press("Shift+Tab")
    page.wait_for_timeout(rng.randint(150, 500))
