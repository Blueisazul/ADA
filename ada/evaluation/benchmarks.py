from dataclasses import dataclass


@dataclass(frozen=True)
class BenchmarkResult:
    name: str
    passed: bool
    duration_seconds: float


def run_benchmark(name: str, action) -> BenchmarkResult:
    import time
    started = time.perf_counter()
    passed = bool(action())
    return BenchmarkResult(name, passed, time.perf_counter() - started)
