# Bazar.com - Distributed and Operating Systems Lab 2

An online bookstore built from Python/Flask microservices in Docker. Lab 2 adds replication, load balancing and a cache to the Lab 1 design.

## Architecture

```text
client -> frontend :5000 (round-robin load balancer + LRU cache)
            |-- search/info --> catalog-1 (primary, host port 5001)
            |                   catalog-2 (backup,  host port 5003)
            |-- purchase -----> order-1, order-2 --> catalog-1
```

- **Catalog**: `catalog-1` decides every write and copies it to `catalog-2`. Before and after each write it sends `DELETE /cache/<id>` to the frontend.
- **Order**: `order-1` and `order-2` each keep their own order log and copy every new order to each other. Order IDs are UUIDs.
- **Frontend**: sends reads to the catalog replicas in turn and purchases to the order replicas in turn. Reads fall back to the other replica; purchases are never retried. `/info/<id>` answers are cached (LRU, `CACHE_SIZE` books, default 5) and carry an `X-Cache: HIT` or `MISS` header.

The design is explained in `docs/lab2-design-report.md`.

## Run it

Requirements: Docker with Compose, and Python 3 on the host.

```bash
docker compose up -d --build
python -m pip install -r requirements-dev.txt
python -m pytest tests
```

The containers must be running, because some tests call ports 5001 and 5003.

To run without the cache:

```bash
CACHE_ENABLED=0 docker compose up -d frontend
```

On Windows PowerShell: `$env:CACHE_ENABLED=0; docker compose up -d frontend`.

## Client

```bash
python client/bazar_cli.py search "distributed systems"
python client/bazar_cli.py info 2
python client/bazar_cli.py purchase 2
```

## REST endpoints

| Service | Method | Path | Behavior |
|---|---|---|---|
| Frontend | GET | `/search/<topic>` | Books on a topic |
| Frontend | GET | `/info/<id>` | Title, quantity and price, from the cache when possible |
| Frontend | POST | `/purchase/<id>` | Buy one copy |
| Frontend | DELETE | `/cache/<id>` | Drop a book from the cache (called by `catalog-1`) |
| Catalog | PATCH | `/update/<id>` | `{"stock_delta": -1}` or `{"price": 55}` |
| Order | GET | `/orders` | The full order log |
| Order | PUT | `/replicate` | Orders copied from the other order replica |
| Each service | GET | `/health` | Health check |

## Experiments

```bash
python experiments/experiment1.py
python experiments/experiment2.py
```

Experiment 1 measures query and purchase response times with the cache on and off; it restarts the frontend itself. Experiment 2 checks that the cache never returns an old value and measures what consistency costs. Results are written to `docs/experiment1.md` and `docs/experiment2.md`, with plots.

## Full validation

```bash
bash tests/run_validation.sh
```

It starts a separate Compose project on ports 5100, 5101 and 5103 with disposable volumes, runs `tests/e2e_validation.py`, writes the output to `docs/sample-output.txt` and the service logs to `docs/service-logs.txt`, then deletes only that test project.

## Data

Each replica stores its data in its own volume. `docker compose down` keeps the volumes; `docker compose down -v` deletes all books and orders.
