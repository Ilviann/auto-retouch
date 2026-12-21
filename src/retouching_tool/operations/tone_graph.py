"""Shared linear-RGB tone mapping graph. All spatial operations have finite support."""

from math import log

from ..onnx_graph import FloatGraph


# Stops relative to white. Interpolate the *change* so a flat curve is an exact gain.
ZONES = (-8, -5, -2.5, -1, 0)


def tone_graph(height, width, radius, *, portrait, preserve_detail, protect_clipping):
    graph = FloatGraph()
    op = graph.op
    border = 2 * radius
    h, w = height + 2 * border, width + 2 * border
    inputs = {"rgb": [1, 3, h, w], "curve": [1, len(ZONES), 1, 1]}
    if portrait:
        inputs["person"] = [1, 1, h, w]
        inputs["protection"] = [1]
        inputs["white_background"] = [1]

    def channel(source, index):
        return graph.slice(source, [index], [index + 1], [1])

    def center(source):
        return graph.slice(source, [border, border], [border + height, border + width], [2, 3])

    def mean(source):
        # Two unpadded box passes. The tile already includes replicated image edges.
        window = 2 * radius + 1
        horizontal = op("AveragePool", source, kernel_shape=[1, window])
        return op("AveragePool", horizontal, kernel_shape=[window, 1])

    def unit(source):
        return op("Clip", source, 0, 1)

    r, g, b = [channel("rgb", i) for i in range(3)]
    y = op("Add", op("Add", op("Mul", .2126, r), op("Mul", .7152, g)), op("Mul", .0722, b))
    guide = op("Div", op("Log", op("Max", y, 1 / 4096)), log(2))
    light = center(guide)
    rgb = center("rgb")

    if preserve_detail or portrait:
        # Guided filter. Regress the illumination and the foreground coverage on
        # local log luminance. Average the coefficients before evaluating them so
        # overlapping windows agree, including at the boundary between two tiles.
        moments = [guide, op("Mul", guide, guide)]
        if portrait:
            moments.extend(("person", op("Mul", guide, "person")))
        stats = mean(op("Concat", *moments, axis=1))
        mu = channel(stats, 0)
        variance = op("Max", 0, op("Sub", channel(stats, 1), op("Mul", mu, mu)))
        denominator = op("Add", variance, .25)  # half a stop, squared
        if preserve_detail:
            a = op("Div", variance, denominator)
            intercept = op("Mul", mu, op("Sub", 1, a))
            base = mean(op("Concat", a, intercept, axis=1))
            light = op("Add", op("Mul", channel(base, 0), light), channel(base, 1))
        if portrait:
            coverage = channel(stats, 2)
            covariance = op("Sub", channel(stats, 3), op("Mul", mu, coverage))
            slope = op("Div", covariance, denominator)
            offset = op("Sub", coverage, op("Mul", slope, mu))
            matte = mean(op("Concat", slope, offset, axis=1))
            refined = unit(op("Add", op("Mul", channel(matte, 0), center(guide)), channel(matte, 1)))
            # Do not extend full protection's edit into zero-coverage background.
            refined = op("Min", refined, op("Mul", 2, center("person")))
            # A coarse silhouette can cover a fringe of a white backdrop. Taper
            # that fringe with the weakest channel, so single-channel clipping
            # in colorful highlights (especially skin) does not lock the pixel.
            neutral = op("ReduceMin", rgb, axes=[1])
            white = unit(op("Div", op("Sub", neutral, .80), .18))
            white = op("Mul", op("Mul", white, white), op("Sub", 3, op("Mul", 2, white)))
            refined = op("Mul", refined, op("Sub", 1, op("Mul", "white_background", white)))
            amount = op("Sub", 1, op("Mul", "protection", op("Sub", 1, refined)))

    # Hat weights vanish exactly outside each zone, including in non-Normal blends.
    ev, remaining = None, 1
    for i, (low, high) in enumerate(zip(ZONES, ZONES[1:])):
        fraction = unit(op("Div", op("Sub", light, low), high - low))
        term = op("Mul", op("Sub", remaining, fraction), channel("curve", i))
        ev = term if ev is None else op("Add", ev, term)
        remaining = fraction
    ev = op("Add", ev, op("Mul", remaining, channel("curve", len(ZONES) - 1)))
    if portrait:
        ev = op("Mul", ev, amount)
    gain = op("Pow", 2, ev)
    if protect_clipping:
        # Smoothly limit only positive changes by the brightest channel's
        # headroom. A saturated red channel must still be allowed to darken.
        peak = op("ReduceMax", rgb, axes=[1])
        delta = op("Max", 0, op("Sub", gain, 1))
        room = op("Sub", 1, peak)
        increase = op("Mul", peak, delta)
        norm = op("Sqrt", op("Add", op("Mul", room, room), op("Mul", increase, increase)))
        safe = op("Div", op("Mul", delta, room), op("Max", norm, 1e-8))
        gain = op("Add", op("Min", 1, gain), safe)
    return graph.encode("local-tone", inputs, unit(op("Mul", rgb, gain)), [1, 3, height, width])
