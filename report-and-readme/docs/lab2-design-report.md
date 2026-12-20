# Bazar.com Lab 2: replication, caching and consistency

## 1. Overview

Bazar.com became slow when the number of buyers grew. In this lab we run two copies of the catalog and order services, balance the load between them, and cache book details in the frontend. The hard part is keeping all the copies correct when a book is sold or its price changes.

```text
client -> frontend (load balancer + cache)
             |-- search, info --> catalog-1 (primary)
             |                    catalog-2 (backup)
             |-- purchase -----> order-1, order-2 --> catalog-1
```

Each service is a Flask application in its own Docker container. Each replica has its own SQLite database in its own volume. All services communicate over REST.

## 2. Load balancing

The frontend keeps a list of replicas for each service and uses them in turn (round-robin). We chose round-robin because the replicas are identical and the requests are small, so measuring the load of each replica would add work without a clear benefit. A lock protects the turn counter, because Flask handles requests in several threads.

If a replica does not answer:

- **A read is sent to the other replica.** Reading twice changes nothing (it is idempotent), so this is safe.
- **A purchase is not retried.** When a reply is lost, the frontend cannot know whether the book was sold. A retry could sell it twice, so we prefer to return an error.

## 3. Catalog replication

We use the primary-backup model. `catalog-1` is the primary and `catalog-2` is the backup. Both answer reads, but only the primary decides writes.

1. If a write reaches the backup, the backup passes it to the primary.
2. The primary takes a lock, so it handles one write at a time.
3. It updates its own database.
4. It sends the new values to the backup and waits for the answer.
5. Only then does it reply to the client.

**Why one primary?** Suppose one copy of a book is left and two customers buy it at the same time through different replicas. If each replica decided alone, both would see one copy and both would sell it. With one primary, the first purchase succeeds and the second gets "Insufficient stock". Our test sends 20 buyers to both replicas for the last 3 copies: exactly 3 succeed and both replicas end at 0.

**Final values, not changes.** The primary sends "the quantity is 3" and not "subtract 1". If the same message arrives twice, the result is still correct.

**When a replica fails:**

| Failure | Reads | Writes | Recovery |
|---|---|---|---|
| Backup is down | Served by the primary | Continue | The backup copies all quantities and prices from the primary before it serves any request |
| Primary is down | Served by the backup | Return 503 | The primary sends all its books to the backup again |

## 4. Cache consistency

The cache holds book details, so it must not keep an old quantity or price after a write. We use server push: the primary sends `DELETE /cache/<id>` to the frontend, and the next read gets the new value from the catalog.

The message is sent twice for each write:

- **Before the write**, as the lab requires.
- **After both replicas are updated.** A customer can read the book between the first message and the write. That puts the old value back in the cache, and the second message removes it.

If the frontend is down, the write continues, because the cache is in its memory and is lost with it. If the frontend is running but does not confirm the first message, the write is refused, because the cache might still show the old value.

**Cache design.** The cache lives in the frontend's memory and holds the answers of `/info/<id>`, at most 5 books by default (`CACHE_SIZE`). When it is full, the least recently used book is removed (LRU). Only answers with status 200 are stored, and purchases are never cached. Each answer carries `X-Cache: HIT` or `MISS`, and `CACHE_ENABLED=0` turns the cache off for experiment 1.

**A slow reader.** A read can fetch the old value from the catalog, then try to store it after the second `DELETE` has already passed. To stop this, the cache keeps a version number for each book. Every `DELETE` increases it, even when the book is not cached. On a miss the frontend notes the number before calling the catalog, and stores the answer only if the number has not changed. One lock protects the entries and the version numbers, and it is never held while the catalog is called.

## 5. Order replication

`order-1` and `order-2` each have their own database, and the frontend sends purchases to them in turn. Each order gets a UUID instead of an auto-increment number, so the two replicas can never create the same order ID. After saving an order, the replica sends it to the other one and waits for the answer. Orders are only added, never changed, so the replicas do not need a primary: the order log is the union of both, and receiving the same order twice is ignored.

If the other replica is down, the order is remembered and sent again once it answers. At startup a replica copies the other's orders and sends all of its own, so both logs match again after a restart. Both replicas still send the stock change to `catalog-1`, which keeps the one-primary rule for the stock.

## 6. Design tradeoffs

| Decision | What we gain | What we pay |
|---|---|---|
| Wait for the backup on every write | A confirmed write is visible on both replicas | Slower writes |
| Keep selling when the backup is down | The store stays open | If the backup is running but cut off from the primary, it can serve old values |
| Stop writes when the primary is down | No risk of two primaries selling the same copy | No purchases until it returns |
| Send the invalidate twice | Closes the gap between the first message and the write | One more request per write |
| Version number per book in the cache | A slow read cannot store an old value | A small table that grows with the number of books |

Replication makes reads scale but adds work to each write. This fits a book store, where customers look at books much more often than they buy them.

## 7. Performance results

All requests were sent one at a time from the host. Full tables and plots are in `docs/experiment1.md` and `docs/experiment2.md`.

| Measurement (average, ms) | Cache off | Cache on |
|---|---|---|
| Query `/info/<id>` | 5.59 | 3.30 (70% hits) |
| Purchase | 26.76 | 33.01 |

- **Queries** were 41% faster with the cache. A hit skips the call to the catalog. A miss still pays for it, so the gain depends on the hit rate. With 7 books and room for 5, about 70% of random reads were hits.
- **Purchases** were 23% slower with the cache, because each write makes the primary send two invalidate messages and wait for them.
- **Consistency held.** In experiment 2, 400 reads right after a write and 1,415 reads made while 100 writes were running never showed an old value. A miss after an invalidate took 5.9 ms against 2.4 ms for a hit. Invalidation and replication made up 87% of the time of a catalog write; the database change itself took only 1.5 ms.

## 8. Known limitations and improvements

- **The primary is a single point of failure for writes.** With three or more replicas, they could elect a new primary (leader election).
- **A purchase is not atomic across the catalog and order services.** If the primary crashes after reducing the stock but before replying, the stock is lower and no order is recorded. A unique ID for each purchase would make retries safe. Two-phase commit is another option.
- **A delayed replication message could overwrite a newer value.** A version number on each book would let the backup ignore old messages.
- **A backup that hangs without crashing delays the first purchase by about 2 seconds.** Later purchases do not wait, and the missed books are sent when it answers again.
- **All containers ran on one computer** and shared its processor, so our measurements do not show the full benefit of replicas on separate machines.

## 9. How to run

Requirements: Docker Desktop and Python 3 on the host.

```bash
docker compose up -d --build
python -m pip install -r requirements-dev.txt
python -m pytest tests
python client/bazar_cli.py search "distributed systems"
python client/bazar_cli.py info 2
python client/bazar_cli.py purchase 2
python experiments/experiment1.py
python experiments/experiment2.py
```

The frontend is on port 5000, `catalog-1` on 5001 and `catalog-2` on 5003. To see which replica served each request, run `docker compose logs frontend`.
