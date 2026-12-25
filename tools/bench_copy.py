#!/usr/bin/env python3
"""Time Portstride builds and worker counts against each other.

Creates its own files in a new folder below --work, copies them in random order
of variants, compares every copy with its source and prints JSON. With --destination,
the copies go to a new folder there instead. It removes only the folders it created.
"""
import argparse
import hashlib
import json
import os
import platform
import random
import shutil
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

MIB = 1024 * 1024


def sizes(name, scale, rng):
    """Relative paths and sizes for one workload."""
    count = lambda full: max(1, int(full * scale))
    if name == "tiny":
        return [(f"f{i:05}", rng.randint(0, 8192)) for i in range(count(5000))]
    if name == "tree":
        return [
            (f"d{i % 20:02}/e{i % 400:03}/f{i:05}", int(min(rng.lognormvariate(8, 1.3), 256 * 1024)))
            for i in range(count(10000))
        ]
    if name == "mixed":
        left, result = int(1024 * MIB * scale), []
        for i in range(count(1000)):
            # Mostly small, a few large, as in a folder of documents and photos.
            size = int(64 * 1024 * 256 ** (rng.random() ** 3))
            if size > left:
                break
            left -= size
            result.append((f"g{i % 10}/f{i:04}", size))
        return result
    if name == "large":
        return [(f"f{i}", int(512 * MIB * scale)) for i in range(4)]
    if name == "single":
        return [("f", int(2048 * MIB * scale))]
    if name.startswith("uniform-"):
        # Files of about one size, to find where the best worker count changes.
        size = int(name.removeprefix("uniform-")) * 1024
        files = max(32, min(3000, int(512 * MIB * scale) // size))
        return [(f"g{i % 10}/f{i:04}", rng.randint(size * 3 // 4, size * 5 // 4)) for i in range(files)]
    raise ValueError(f"unknown workload: {name}")


def create(folder, files, rng):
    for path, size in files:
        target = folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "xb") as out:
            while size:
                part = min(size, 8 * MIB)
                out.write(rng.randbytes(part))
                size -= part


def digests(folder):
    """Every file below `folder` with its hash. Reading also warms the cache."""
    found = {}
    for path in sorted(folder.rglob("*")):
        # macOS adds `._` files itself on volumes such as exFAT.
        if path.is_file() and not path.name.startswith("._"):
            with open(path, "rb") as file:
                found[str(path.relative_to(folder))] = hashlib.file_digest(file, "sha256").hexdigest()
    return found


def parse_variant(text):
    """`name=program` or `name=program@workers`."""
    name, _, rest = text.partition("=")
    program, _, workers = rest.partition("@")
    if not name or not program:
        raise argparse.ArgumentTypeError("expected name=program or name=program@workers")
    return name, program, int(workers) if workers else None


def run_once(variant, source, expected, work):
    _, program, workers = variant
    destination = Path(tempfile.mkdtemp(prefix="copy-", dir=work))
    command = [program, "copy", str(source), "--destination", str(destination), "--accept-metadata-loss"]
    if workers:
        command += ["--workers", str(workers)]
    start = time.perf_counter()
    done = subprocess.run(command, capture_output=True, text=True)
    elapsed = time.perf_counter() - start
    if done.returncode != 0:
        raise RuntimeError(f"{command}: exit {done.returncode}\n{done.stdout}{done.stderr}")
    if digests(destination) != {f"{source.name}/{path}": value for path, value in expected.items()}:
        raise RuntimeError(f"{command}: the copy differs from its source")
    shutil.rmtree(destination)
    return elapsed


def summarize(times):
    return {
        "median_s": round(statistics.median(times), 3),
        "min_s": round(min(times), 3),
        "max_s": round(max(times), 3),
        "runs": len(times),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--destination", type=Path, help="an existing folder on the drive to measure")
    parser.add_argument("--workload", required=True)
    parser.add_argument("--variant", type=parse_variant, action="append", required=True)
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--scale", type=float, default=1.0)
    parser.add_argument("--seed", type=int, default=1)
    options = parser.parse_args()
    rng = random.Random(options.seed)
    files = sizes(options.workload, options.scale, rng)
    total = sum(size for _, size in files)
    places = [options.work, options.destination or options.work]
    if any(shutil.disk_usage(place).free < 3 * total + 10 * 1024 * MIB for place in places):
        parser.error("not enough free space for a safe measurement")
    work = Path(tempfile.mkdtemp(prefix="portstride-bench-", dir=options.work))
    copies = work
    try:
        if options.destination:
            copies = Path(tempfile.mkdtemp(prefix="portstride-bench-", dir=options.destination))
        source = work / "source"
        source.mkdir()
        create(source, files, rng)
        expected = digests(source)
        times = {variant[0]: [] for variant in options.variant}
        for _ in range(options.repeat):
            for variant in rng.sample(options.variant, len(options.variant)):
                times[variant[0]].append(run_once(variant, source, expected, copies))
    finally:
        if copies != work:
            shutil.rmtree(copies)
        shutil.rmtree(work)
    print(json.dumps({
        "workload": options.workload,
        "files": len(files),
        "bytes": total,
        "seed": options.seed,
        "macos": platform.mac_ver()[0],
        "cache": "source read before each batch; not cleared",
        "open_files": os.sysconf("SC_OPEN_MAX"),
        "integrity": "every copy matched its source",
        "results": {name: summarize(values) for name, values in times.items()},
    }))


if __name__ == "__main__":
    main()
