"""Compare host-to-host float32 resizes on generated RGB data with the prepared ONNX provider."""

import argparse
import ctypes
from pathlib import Path
import platform
from statistics import median
from time import perf_counter

import numpy as np
import onnxruntime as ort

from retouching_tool.config import SCALING_METHODS, ScalingSettings
from retouching_tool.environment import read_ready_backends
from retouching_tool.imaging.scaling import resize_rgb
from retouching_tool.operations.scale_graph import OnnxResize, use_onnx


# Width, height in processing orientation. IAT scales signed corrections back up.
CASES = {
    "analysis": ((4000, 6000), (341, 512), True, False),
    "correction": ((341, 512), (4000, 6000), False, True),
    "reduce": ((4000, 6000), (3333, 5000), False, False),
    "restore": ((3333, 5000), (4000, 6000), False, False),
    "skin": ((3000, 4000), (256, 256), True, False),
    "faces": ((6000, 4000), (640, 427), True, False),
    "foreground": ((4000, 6000), (192, 192), True, False),
    "medium": ((2000, 3000), (256, 256), True, False),
    "small-guide": ((2250, 3000), (96, 128), True, False),
    "portrait-guide": ((4000, 6000), (85, 128), True, False),
    "large-guide": ((2000, 3000), (683, 1024), True, False),
    "small": ((1000, 1500), (256, 256), True, False),
    "three-mp": ((1500, 2000), (256, 256), True, False),
    "four-mp": ((1600, 2500), (256, 256), True, False),
    "medium-correction": ((384, 512), (3000, 4000), False, True),
    "large-correction": ((768, 1024), (3000, 4000), False, True),
    "medium-restore": ((3333, 5000), (3600, 5400), False, False),
    "wide-reduce": ((6000, 2880), (5000, 2400), False, False),
    "wide-restore": ((5000, 2400), (6000, 2880), False, False),
    "tensor-input": ((3333, 5000), (512, 512), False, True),
    "tensor-gain": ((512, 512), (3333, 5000), False, True),
}


def peak_mib():
    # PROCESS_MEMORY_COUNTERS starts with two DWORDs followed by eight SIZE_T values.
    counters = (ctypes.c_size_t * 9)()
    kernel = ctypes.windll.kernel32
    process = ctypes.c_void_p(-1)
    if not kernel.K32GetProcessMemoryInfo(process, ctypes.byref(counters), ctypes.sizeof(counters)):
        raise ctypes.WinError()
    return counters[1] / 1024**2


def compare(source, target, encode, signed, method, pixels, backend, trials, *, tensor=None):
    down = source[0] > target[0]
    settings = ScalingSettings(method, "bilinear") if down else ScalingSettings("bilinear", method)
    times = {"torch" if tensor is not None else "numpy": [], "onnx": []}
    if tensor is not None:
        from retouching_tool.operations.alibaba_inference import _sample
    error = 0.
    for index in range(trials):
        results = {}
        for engine in times if index % 2 == 0 else reversed(times):
            start = perf_counter()
            if engine == "numpy":
                result = resize_rgb(pixels, target, settings, encode_srgb=encode, signed=signed)
            elif engine == "torch":
                result = _sample(tensor, target[::-1], settings)[0].permute(1, 2, 0).numpy()
            else:
                plan = OnnxResize(source, target, method, backend, encode=encode, signed=signed)
                result = plan(pixels)
                del plan
            times[engine].append(perf_counter() - start)
            results[engine] = result
            del result
        for row in range(0, target[1], 64):
            a, b = (rgb[row:row+64] for rgb in results.values())
            difference = float(np.abs(a - b).max())
            if not difference <= 1e-5:
                raise ValueError(f"{method} error {difference} at row block {row}")
            error = max(difference, error)
        del results
    cpu, accelerated = map(median, times.values())
    selected = tensor is None and use_onnx(backend, source, target, method, encode)
    print(f"{method:18s} {cpu:.4f} s / {accelerated:.4f} s = {cpu / accelerated:.3f}x  "
          f"max error {error:.3g}  selected {'ONNX' if selected else next(iter(times))}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", nargs="+", choices=CASES, default=list(CASES))
    parser.add_argument("--methods", nargs="+", choices=sorted(set().union(*SCALING_METHODS.values())))
    parser.add_argument("--trials", type=int, default=3)
    args = parser.parse_args()
    backend, pytorch = read_ready_backends(Path(__file__).resolve().parents[1])
    if args.trials < 1:
        parser.error("--trials must be positive")
    print(f"Python {platform.python_version()}, NumPy {np.__version__}, "
          f"ONNX Runtime {ort.__version__} {backend}, {args.trials} paired trials", flush=True)
    # Model sessions normally load the provider before resampling. Exclude one-time driver startup.
    OnnxResize((64, 64), (32, 32), "area", backend)(np.zeros((64, 64, 3), np.float32))
    for case in args.cases:
        source, target, encode, signed = CASES[case]
        print(f"{case} {source} -> {target}  encode={encode} signed={signed}", flush=True)
        pixels = np.random.default_rng(20261216).random((*reversed(source), 3), np.float32)
        if signed:
            pixels -= .5
        tensor = None
        if case.startswith("tensor-"):
            if pytorch != "cpu":
                print("Skipping the CPU tensor comparison on this PyTorch setup.")
                continue
            import torch
            print(f"PyTorch {torch.__version__}, {torch.get_num_threads()} threads")
            tensor = torch.from_numpy(pixels).permute(2, 0, 1)[None]
            if case == "tensor-gain":
                tensor = tensor.contiguous()
            pixels = tensor[0].permute(1, 2, 0).numpy()
        for method in SCALING_METHODS["downscale" if source[0] > target[0] else "upscale"]:
            if args.methods is None or method in args.methods:
                compare(source, target, encode, signed, method, pixels, backend, args.trials, tensor=tensor)
        del pixels, tensor
    print(f"Peak process working set {peak_mib():.1f} MiB")


if __name__ == "__main__":
    main()
