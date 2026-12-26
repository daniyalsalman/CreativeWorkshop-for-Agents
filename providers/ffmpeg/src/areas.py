"""Which part of the picture to hide at each moment. Plain arithmetic: no video, no files.

Hiding too much is harmless and hiding too little shows someone's face, so every doubt is settled by
hiding more: each mask covers an area from where it is to where it is about to be, and parts of a
mask's pixel count as whole ones.
"""
import math
from bisect import bisect_left, bisect_right


def masks(tracks, size, rate, grow, linger, oval, frame_duration=0, coverage=None):
    """Yield one grey picture (0 shown, 255 hidden) for each 1/rate of a second, without end.

    tracks  [[(time, x, y, width, height)]] with boxes as fractions of the picture
    size    width and height of a mask, in pixels
    """
    spans = [(track[0][0] - linger, track[-1][0] + linger, track, [box[0] for box in track]) for track in tracks]
    clear = bytes(size[0] * size[1])
    n = 0
    while True:
        # A little early and late: file clocks are rounded, and a sighting counts for its whole picture.
        start = n / rate - 0.01
        end = n / rate + max(1 / rate, frame_duration) + 0.01
        mask = None
        for index, (first, last, track, times) in enumerate(spans):
            if start <= last and end >= first:
                if mask is None:
                    mask = bytearray(clear)
                a, b = max(start, first), min(end, last)
                left, right = bisect_left(times, a), bisect_right(times, b)
                # A fast turn or a change of size can reach beyond both interpolated endpoints.
                boxes = [box[1:] for box in track[left:right]]
                boxes += _at(track, a, left) + _at(track, b, right)
                painted = _paint(mask, size, _around(boxes), grow, oval)
                if painted and coverage is not None:
                    # Record contiguous runs of mask indices, even for overlapping tracks.
                    runs = coverage[index]
                    if runs and runs[-1][1] == n:
                        runs[-1][1] += 1
                    else:
                        runs.append([n, n + 1])
        yield bytes(mask) if mask is not None else clear
        n += 1


def _at(track, t, index):
    """Interpolate between sightings. During the extra time, cover both the last sighting and its projected path."""
    if len(track) == 1:
        return [track[0][1:]]
    if 0 < index < len(track):
        return [_between(track[index - 1], track[index], t)]
    seen, near = (track[0], track[1]) if index == 0 else (track[-1], track[-2])
    x, y, width, height = _between(seen, near, t)
    # Cover a subject moving closer without shrinking below its last known size.
    return [seen[1:], (x, y, max(width, seen[3]), max(height, seen[4]))]


def _between(a, b, t):
    k = (t - a[0]) / (b[0] - a[0]) if b[0] != a[0] else 0
    return tuple(p + (q - p) * k for p, q in zip(a[1:], b[1:]))


def _around(boxes):
    x, y = min(b[0] for b in boxes), min(b[1] for b in boxes)
    return x, y, max(b[0] + b[2] for b in boxes) - x, max(b[1] + b[3] for b in boxes) - y


def _paint(mask, size, box, grow, oval):
    width, height = size
    # one pixel more on each side, because the edge turns soft when the mask is enlarged
    across, down = box[2] * width * (0.5 + grow) + 1, box[3] * height * (0.5 + grow) + 1
    x, y = (box[0] + box[2] / 2) * width, (box[1] + box[3] / 2) * height
    painted = False
    for row in range(max(0, math.floor(y - down)), min(height, math.ceil(y + down))):
        reach = across
        if oval:
            away = max(0.0, row - y, y - row - 1) / down       # the part of this row nearest the middle
            reach *= math.sqrt(max(0.0, 1 - away * away))
        left, right = max(0, math.floor(x - reach)), min(width, math.ceil(x + reach))
        if left < right:
            painted = True
            mask[row * width + left:row * width + right] = b"\xff" * (right - left)
    return painted
