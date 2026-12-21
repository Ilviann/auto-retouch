"""Bounded native-resolution sampling shared by the blur detectors."""


def luminance_patches(pixels):
    """Sample at most 36 square patches, keeping enough detail to resolve a blur kernel."""
    import numpy as np

    h, w = pixels.shape[:2]
    n = min(256, w, h) // 2 * 2
    if n < 96:
        return
    luma = np.array([.2126, .7152, .0722], np.float32)

    def offsets(size):
        count = min(6, 1 + round((size - n) / (n * .8)))
        return np.linspace(0, size - n, count, dtype=int)

    for y in offsets(h):
        for x in offsets(w):
            yield pixels[y:y+n, x:x+n] @ luma


def bilinear(image, x, y):
    """Bilinear samples at interior coordinates."""
    i, j = x.astype(int), y.astype(int)
    dx, dy = x - i, y - j
    return ((1 - dy) * ((1 - dx) * image[j, i] + dx * image[j, i + 1])
            + dy * ((1 - dx) * image[j + 1, i] + dx * image[j + 1, i + 1]))
