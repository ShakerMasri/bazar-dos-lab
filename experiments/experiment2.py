"""Experiment 2: is the cache consistent, and what does consistency cost?

Run on the host while the containers are up:  python experiments/experiment2.py
Results: docs/experiment2.md (tables) and docs/experiment2.png (plot).

It sells copies of one book, so it first adds stock and puts it back at the end.
The purchases it makes stay in the order log.
"""
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

FRONTEND = "http://127.0.0.1:5000"
PRIMARY = "http://127.0.0.1:5001"
BACKUP = "http://127.0.0.1:5003"
BOOK_ID = 1
ROUNDS = 200             # write-then-read rounds in part 1
CONCURRENT_WRITES = 100  # writes made while readers are running in part 2
READERS = 8
DOCS = Path(__file__).resolve().parent.parent / "docs"


def timed(method, url, **kwargs):
    """Send a request. Return the response and how long it took in ms."""
    start = time.perf_counter()
    response = requests.request(method, url, timeout=15, **kwargs)
    elapsed = (time.perf_counter() - start) * 1000
    response.raise_for_status()
    return response, elapsed


def read_book():
    """Read the book through the frontend: (quantity, HIT or MISS, ms)."""
    response, elapsed = timed("GET", f"{FRONTEND}/info/{BOOK_ID}")
    return response.json()["quantity"], response.headers.get("X-Cache"), elapsed


def stock(url=PRIMARY):
    """Read the quantity straight from one catalog, without the cache."""
    return timed("GET", f"{url}/info/{BOOK_ID}")[0].json()["quantity"]


def change_stock(delta):
    return timed("PATCH", f"{PRIMARY}/update/{BOOK_ID}", json={"stock_delta": delta})


def server_timing(response):
    """'invalidate;dur=1.5, total;dur=4' -> {'invalidate': 1.5, 'total': 4.0}"""
    parts = (part.strip().split(";dur=") for part in response.headers["Server-Timing"].split(","))
    return {name: float(value) for name, value in parts}


def part1_write_then_read():
    """Fill the cache, write, then read: the read must be a miss with the new value."""
    hits, misses, timings = [], [], []
    stale = wrong_state = 0
    expected = stock()
    read_book()  # fill the cache

    for number in range(ROUNDS):
        quantity, state, elapsed = read_book()
        hits.append(elapsed)
        stale += quantity != expected
        wrong_state += state != "HIT"

        # Pairs of purchases and updates, so that both kinds of write are
        # followed by reads from both catalog replicas.
        if number % 4 < 2:
            timed("POST", f"{FRONTEND}/purchase/{BOOK_ID}")
        else:
            timings.append(server_timing(change_stock(-1)[0]))
        expected -= 1

        quantity, state, elapsed = read_book()  # this also refills the cache
        misses.append(elapsed)
        stale += quantity != expected
        wrong_state += state != "MISS"

    return hits, misses, timings, stale, wrong_state


def part2_reads_during_writes():
    """Readers run while the stock only goes down.

    A read that starts after a write was confirmed must never show more copies
    than that write left.
    """
    confirmed = stock()
    running = True

    def reader():
        total = stale = 0
        while running:
            limit = confirmed  # taken before the request is sent
            total += 1
            stale += read_book()[0] > limit
        return total, stale

    with ThreadPoolExecutor(max_workers=READERS) as pool:
        futures = [pool.submit(reader) for _ in range(READERS)]
        try:
            for _ in range(CONCURRENT_WRITES):
                confirmed = change_stock(-1)[0].json()["quantity"]
        finally:
            running = False
        results = [future.result() for future in futures]

    final_match = read_book()[0] == stock(PRIMARY) == stock(BACKUP)
    return sum(r[0] for r in results), sum(r[1] for r in results), final_match


def row(name, values):
    ordered = sorted(values)
    p95 = ordered[int(0.95 * (len(ordered) - 1))]
    return (f"| {name} | {len(values)} | {statistics.mean(values):.2f} | "
            f"{statistics.median(values):.2f} | {p95:.2f} |")


def draw(path, reads, write_parts):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    ink, muted, blue = "#191919", "#666666", "#257de0"
    plt.rcParams.update({"font.size": 11, "text.color": ink})
    # One shared scale, so bar lengths can be compared between the two plots.
    figure, axes = plt.subplots(2, 1, figsize=(8, 4.8), height_ratios=[2, 3], sharex=True)
    axes[0].set_xlim(0, 1.12 * max([*reads.values(), *write_parts.values()]))
    for axis, title, data in (
        (axes[0], "Reading a book through the frontend", reads),
        (axes[1], "Where the time of one catalog write goes", write_parts),
    ):
        bars = axis.barh(list(data), list(data.values()), height=0.45, color=blue)
        axis.bar_label(bars, fmt="%.2f", padding=5, color=ink)
        axis.invert_yaxis()
        axis.set_title(title, loc="left", fontsize=12, fontweight="bold")
        axis.set_xticks([])
        axis.tick_params(axis="y", length=0, labelcolor=ink)
        axis.spines[["top", "right", "bottom"]].set_visible(False)
        axis.spines["left"].set_color("#c2c2c2")
    axes[1].set_xlabel("Average time in milliseconds", color=muted)
    figure.tight_layout(h_pad=2)
    figure.savefig(path, dpi=160, facecolor="white")


def main():
    read_book()
    if read_book()[1] != "HIT":
        sys.exit("The second read of a book is not 'X-Cache: HIT'. "
                 "The frontend cache is missing or turned off.")

    # 10 more than will be sold, so the final quantity differs from the first one.
    added = ROUNDS + CONCURRENT_WRITES + 10
    before = stock()
    change_stock(added)
    try:
        hits, misses, timings, stale, wrong_state = part1_write_then_read()
        reads, stale_reads, final_match = part2_reads_during_writes()
    finally:
        difference = before - stock()
        if difference:
            change_stock(difference)

    invalidate = [t["invalidate"] for t in timings]
    replicate = [t["replicate"] for t in timings]
    total = [t["total"] for t in timings]
    database = [t["total"] - t["invalidate"] - t["replicate"] for t in timings]
    mean = statistics.mean
    share = 100 * (mean(invalidate) + mean(replicate)) / mean(total)
    passed = stale == wrong_state == stale_reads == 0 and final_match

    report = f"""# Experiment 2: cache consistency

Generated by `experiments/experiment2.py` on {time.strftime("%Y-%m-%d %H:%M")}.

## Is the cache consistent?

| Check | Checked | Failures |
|---|---|---|
| A read after a write shows the new quantity | {2 * ROUNDS} reads | {stale} |
| The read before a write is a HIT, the read after it is a MISS | {2 * ROUNDS} reads | {wrong_state} |
| Reads made while {CONCURRENT_WRITES} writes are running never show an old quantity | {reads} reads | {stale_reads} |
| At the end, the cache, catalog-1 and catalog-2 agree | 1 check | {0 if final_match else 1} |

**Result: {"PASSED" if passed else "FAILED"}**

## What does it cost?

Times in milliseconds.

| Measurement | Samples | Average | Median | 95th percentile |
|---|---|---|---|---|
{row("Read, cache hit", hits)}
{row("Read, cache miss after an invalidate", misses)}
{row("Write, total inside the catalog", total)}
{row("- changing the database", database)}
{row("- two invalidate messages to the cache", invalidate)}
{row("- copying the change to catalog-2", replicate)}

A cache miss took {mean(misses) / mean(hits):.1f} times as long as a hit ({mean(misses) - mean(hits):.2f} ms more on average).
Consistency (invalidation and replication) was {share:.0f}% of the time of a catalog write.

![Average times](experiment2.png)

Reads are timed at the client. The parts of a write are timed inside catalog-1.
"""
    DOCS.mkdir(exist_ok=True)
    (DOCS / "experiment2.md").write_text(report, encoding="utf-8")
    draw(DOCS / "experiment2.png",
         {"Cache hit": mean(hits), "Cache miss": mean(misses)},
         {"Change the database": mean(database),
          "Invalidate the cache (twice)": mean(invalidate),
          "Copy to catalog-2": mean(replicate)})
    print(report)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
