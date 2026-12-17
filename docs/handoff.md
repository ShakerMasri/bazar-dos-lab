# Partner handoff: Lab 2

The catalog side of Lab 2 is finished and tested: load balancer, two catalog replicas, their synchronization, cache invalidation and the experiment 2 script.

Remaining: the cache, the order replicas and experiment 1. Please do the cache first, because experiment 2 cannot run without it.

## How the system works now

```text
client -> frontend :5000
            |-- search/info, round-robin --> catalog-1 (primary, host port 5001)
            |                                catalog-2 (backup,  host port 5003)
            |-- purchase --> order --> catalog-1
```

- **Reads** go to both catalogs in turn. If one is down, the frontend uses the other.
- **Writes** are done only by `catalog-1`, one at a time. It then copies the new values to `catalog-2`. A write sent to `catalog-2` is passed to `catalog-1`.
- **Purchases are never retried** by the frontend. If a reply is lost, the book may already be sold, and a retry could sell it twice. Please keep it that way.
- **Three new books** were added: 5 (distributed systems), 6 and 7 (undergraduate school).

## Run it

```powershell
git checkout main
git pull
docker compose down --remove-orphans
docker compose up -d --build
python -m pip install -r requirements-dev.txt
python -m pytest tests
```

Expected result: `20 passed`. The containers must be running, because some tests call ports 5001 and 5003.

## Remaining 1: the cache (in `frontend/`)

Cache the answers of `/info/<id>` inside the frontend process, with a size limit and LRU replacement. Only cache answers with status 200. Never cache purchases.

### The endpoint the catalog already calls

```text
DELETE /cache/<id>
```

- Remove that book from the cache and return 200. Returning 404 when the book is not cached is also fine.
- Answer within 1 second. If the cache times out or returns a 5xx, the catalog refuses the write with 503, because the cache might still hold the old value.
- It is called **twice for each write**: once before the database changes (the lab requires this) and once after both catalogs are updated.
- Today it returns 404 because the endpoint does not exist yet. You can see the calls with `docker compose logs catalog-1`.

### One race to handle

A slow reader can fetch the old value, then store it after the second `DELETE` has already passed. The cache would then keep a wrong value. To prevent it:

1. Keep a version number for each book, starting at 0.
2. Every `DELETE /cache/<id>` increases that number, **even if the book is not in the cache**.
3. On a cache miss, remember the number before asking the catalog.
4. Store the answer only if the number has not changed.

Use one lock for the cache data and the version numbers, because Flask handles requests in several threads. Do not hold the lock while calling the catalog.

### Two things the experiments need

- A response header on `/info`: `X-Cache: HIT` or `X-Cache: MISS`.
- An environment variable that turns the cache off, for example `CACHE_ENABLED=0`.

### Check that it works

```powershell
python experiments/experiment2.py
```

The script writes `docs/experiment2.md` and `docs/experiment2.png`. If the result is `PASSED`, the cache works correctly with the catalog. `FAILED` means some reads returned an old value: check the version numbers first.

## Remaining 2: order replicas (in `order/`)

Run `order-1` and `order-2`, each with its own volume, and keep their order logs identical.

- In `compose.yaml`, the frontend only needs the new addresses:
  `ORDER_URLS: http://order-1:5000,http://order-2:5000`
- `order_id` is `AUTOINCREMENT` now. With two databases, both would create order 1, 2, 3. You need IDs that cannot repeat, such as a UUID.
- `catalog/replication.py` shows one way to copy writes, and to resend what the other replica missed while it was down.
- `order/Dockerfile` copies files by name (`COPY app.py database.py ./`). Add any new file there, or the container will not start.
- Renaming `order` to `order-1` also means changing the name in `tests/e2e_validation.py` (`count_orders`) and `tests/run_validation.sh` (the `logs` line).
- Leave `CATALOG_URL` in the order services as `http://catalog-1:5000`.

## Remaining 3: experiment 1

Measure the average response time of a query and of a purchase, with the cache on and with it off. Put a table, a plot and a short explanation in `docs/`.

## Report

The draft is `docs/lab2-design-report.md`. Add the cache design and the order replication where it says `TODO`, and keep the whole report within three pages.

## Not done or not checked yet

- `tests/run_validation.sh` was updated for the new services, but has not been run since Lab 2 started. Run it once the order replicas are ready. It also writes the output file we have to submit.
- If `catalog-1` is down, reads still work but purchases return 503.
- If `catalog-1` crashes in the middle of a purchase, the stock can go down without an order being recorded. The lab does not ask us to solve this, so it goes in the report as a limitation.
- `README.md` still describes Lab 1.
