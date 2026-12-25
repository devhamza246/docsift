# Deploying the public demo (shared nginx ingress + Cloudflare Tunnel)

> **These steps change the server's public exposure. The build did not perform them.** Nothing below has been run
> against the live host; check the host facts in section 1 yourself immediately before you act.

The demo has **no authentication** by design, and a visitor sees only the documents of their own browser session
(random document ids are the only access control). Anything uploaded is sent to a third-party model provider (Anthropic) for
processing; the UI says so and visitors should only upload non-sensitive documents. What keeps a public instance
safe is configuration: a 5 MB / 5 page upload limit, per-IP rate limits, a daily spend cap, a queue limit and a
scheduled data reset. Do the steps in order and do not skip the limits.

## 1. Pre-flight (read-only)

```bash
ss -ltn                                   # which ports are listening, and on which address
docker ps --format '{{.Names}}\t{{.Ports}}'
docker network ls
```

Look for: host ports `8790` (API) and `8791` (UI) must not already be listening
(`ss -ltn | grep -E ':(8790|8791)\b'` prints nothing); the network `ingress_default` exists
(`docker network ls | grep ingress_default`); no existing container is named `docsift-demo-*`.

Names: deploy from a clone with its own compose project name (for example `~/docsift-demo`, `-p docsift-demo` on every
command; `deploy.sh` does this). The containers are then `docsift-demo-api-1`, `-worker-1`, `-ui-1`, `-postgres-1`,
`-redis-1`, `-minio-1`. The development stack (`make dev-db`) uses a different project (`docsift-dev`), so it never
touches a deployment. Never point a public instance at a database the test suite uses: the tests truncate tables.

Memory (measured with `docker stats --no-stream` on a throwaway project after one failed upload with no API key;
one browser session open on the UI):

| Container | Measured | Limit |
|---|---|---|
| api | 174 MiB | 768 m |
| worker (Celery) | 173 MiB | 768 m |
| maintenance (Celery + beat, scheduled jobs) | not measured | 384 m |
| ui (Streamlit, one open session) | 97 MiB | 512 m |
| postgres | 26 MiB | 384 m |
| redis | 4 MiB | 192 m |
| minio | 210 MiB | 512 m |
| **Total** | **about 685 MiB** | |

These are idle measurements. A real 5-page scan extraction needs more worker memory, and the 768 m worker limit is an
assumption still to be verified on the real host. Check that the host has about that much memory free. Limits: api 768 m, worker 768 m, maintenance 384 m, ui 512 m, postgres 384 m,
redis 192 m, minio 512 m.

## 2. Configure `.env`

```bash
git clone <repo-url> ~/docsift-demo && cd ~/docsift-demo
cp .env.example .env && chmod 600 .env      # .env is git-ignored; never commit it
cp deploy.env.example deploy.env            # git-ignored, non-secret overrides
cp docker-compose.override.example.yml docker-compose.override.yml   # git-ignored, see section 4
```

`deploy.sh` refuses to run without `.env`: the compose fallbacks for `POSTGRES_PASSWORD` and the S3 credentials
(`docsift`, `docsift-secret`) exist only for local throwaway checks and must never be used on the public instance.
`.env.example` lists the app settings for local development (loopback addresses). In the deployed stack
`docker-compose.yml` supplies the container addresses itself, so only set what you want to change. Edit `.env`:

```ini
POSTGRES_PASSWORD=<a long random value>
ANTHROPIC_API_KEY=<key>          # a key created for this demo only, with a spend limit at the provider
S3_ACCESS_KEY=<random>           # MinIO root user, also used by the app
S3_SECRET_KEY=<a long random value>
# DOCSIFT_BIND stays unset = 127.0.0.1. Do NOT set 0.0.0.0: the app has no auth.
```

`deploy.env` (non-secret, layered after `.env` by `deploy.sh`):

```ini
DOCSIFT_API_PORT=8790
DOCSIFT_UI_PORT=8791
DAILY_SPEND_CAP_USD=2        # the demo pauses itself at this daily total (UTC day)
RATE_LIMIT_PER_MIN=20        # per client IP, on uploads and review submissions
MAX_UPLOADS_PER_DAY=30       # per client IP, new documents in 24 h (in memory: a restart clears it)
TRUST_PROXY_HEADERS=true     # behind nginx/Cloudflare only
```

To change `S3_ACCESS_KEY` / `S3_SECRET_KEY` later, edit `.env` (at least 3 and 8 characters) and run `./deploy.sh`. MinIO
takes its root credentials from the environment on every start, so stored uploads stay readable and the old keys stop
working. Do not remove the `miniodata` volume for this: that deletes the uploads.

Why `TRUST_PROXY_HEADERS=true`: per-IP limits key on the socket peer. Behind the proxy the peer is always the
Streamlit container, so without it every visitor shares one bucket. With it set, the app reads `CF-Connecting-IP`
(then the first `X-Forwarded-For` entry), which `docsift.conf` sets from a trusted source and overwrites on every
request. **It must stay `false` anywhere the UI is reachable without that nginx in front**, because those headers
are client-supplied and a visitor could spoof a new IP on every request.

Leave `DEMO_RESET_INTERVAL_H` at its default (6 hours): uploads and extraction data are wiped on that schedule
(spend history is kept, so a reset does not reset the cap).

## 3. Start and verify locally

```bash
./deploy.sh                      # = docker compose -p docsift-demo ... up -d --wait
curl -s http://127.0.0.1:8790/health          # {"status":"ok"}
curl -s http://127.0.0.1:8790/status          # status, spend_today_usd, cap_usd, resets_at, pending
curl -s http://127.0.0.1:8791/_stcore/health  # ok
```

Startup order: postgres, redis, minio healthy; then `api` runs `alembic upgrade head`, creates the storage bucket
and becomes healthy; then `worker` (documents), `maintenance` (scheduled jobs) and `ui` start. MinIO, Postgres and Redis are not
published on the host. `deploy.sh` first pulls the images CI built and scanned for the checkout's commit
(the `api` and `ui` images under `ghcr.io/devhamza246/`, tagged with the SHA; needs `docker login ghcr.io` with a `read:packages`
token on the host) and starts them with `--no-build`. If the pull fails, CI has not published that commit yet or the
checkout has local edits, it stops and leaves the running stack as it is, because a local build would skip CI's image
scan. `DOCSIFT_IMAGE_MODE=build ./deploy.sh` (or `make up`) builds on the host on purpose. Deploy only after CI is green
on the commit you pulled.

To check without touching the real project, use a throwaway one on other ports (no override, so it is isolated):
`DOCSIFT_API_PORT=18790 DOCSIFT_UI_PORT=18791 docker compose -p docsift-check -f docker-compose.yml up -d --build --wait`
and `docker compose -p docsift-check down -v` afterwards.

## 4. Join the ingress network and install the nginx server block

The shared nginx (`my_portfolio_nginx`, in `/mnt/Data/Github/homelab/services/ingress`) terminates TLS and the Cloudflare tunnel
reaches it. It routes by hostname to containers on `ingress_default`. Only the **UI** is routed; the API is never
published through nginx.

### 4a. Let the UI join `ingress_default`

`docker-compose.override.yml` (copied from `docker-compose.override.example.yml` in section 2, git-ignored):

```yaml
services:
  ui:
    networks:
      docsift: {}
      ingress_default:
        aliases: [docsift-ui]
networks:
  ingress_default:
    external: true
```

Only `ui` joins `ingress_default`; never attach `api` there (it is unauthenticated, and with
`TRUST_PROXY_HEADERS=true` any container that can reach it could spoof `CF-Connecting-IP` to dodge the rate limit).
`ingress_default` must contain only trusted containers: `docsift.conf` trusts `CF-Connecting-IP` on port 80 exactly
like Stacklight's.

`deploy.sh` picks the override up automatically; re-run `./deploy.sh`.

### 4b. Install `docsift.conf` (changes the live ingress: do this only when you mean to)

`docsift.hamzacodes.dev` is already registered as a Cloudflare public hostname by the owner, pointing at the shared
nginx, so no Cloudflare change is needed. The server block is `docs/ingress/docsift.conf` (it reads the client IP like
`stacklight.conf`, proxies WebSockets for Streamlit's `/_stcore/stream`, allows 6 MB bodies, and uses
`docsift_`-prefixed map variables so they cannot collide with other conf files). Install it:

```bash
cp docs/ingress/docsift.conf /mnt/Data/Github/homelab/services/ingress/nginx/conf.d/docsift.conf
docker exec my_portfolio_nginx nginx -t              # must print "syntax is ok" and "test is successful"
docker exec my_portfolio_nginx nginx -s reload       # graceful; existing connections are kept
cd /mnt/Data/Github/homelab && git add services/ingress/nginx/conf.d/docsift.conf && git commit -m "ingress: add docsift.hamzacodes.dev"
```

If `nginx -t` fails, delete the copied file (`rm /mnt/Data/Github/homelab/services/ingress/nginx/conf.d/docsift.conf`) and do not
reload. nginx resolves `docsift-ui` at request time, so it starts and reloads fine while the demo is down (visitors
get a 502 until the UI is up).

## 5. Check it end to end

```bash
curl -sI https://docsift.hamzacodes.dev/_stcore/health     # HTTP 200
```

Open `https://docsift.hamzacodes.dev` in a private window: the two tabs render and the privacy notices are visible.
Upload a small PDF from `evals/dataset/`, watch it finish, open the review queue. Then check the rate limit sees real
client IPs: temporarily set `RATE_LIMIT_PER_MIN=3` in `deploy.env`, `./deploy.sh`, send four uploads quickly from one
network and confirm the fourth is refused; a phone on mobile data must still be served. If everyone is limited
together, `TRUST_PROXY_HEADERS` is not taking effect. Restore the real value afterwards.

## 6. Operate

| Need | Command |
|---|---|
| Logs | `docker compose -p docsift-demo logs -f api worker maintenance ui` |
| Health and spend | `curl -s http://127.0.0.1:8790/status` (`status`, `spend_today_usd`, `cap_usd`, `pending`) |
| Container state / memory | `docker compose -p docsift-demo ps`, `docker stats --no-stream` |
| Manual reset of the demo data | `docker compose -p docsift-demo exec worker python -m app.cli reset-demo` (see warning below) |

**Manual reset warning.** It deletes every document, extraction and stored upload (spend history is kept).
By default queued/processing documents are left alone; `--force` also deletes those, which makes a document that is
mid-processing fail. Do not use `--force` unless `/status` shows `pending: 0` or you accept that.
Corrections are deleted too: export them first (`export-corrections --out /tmp/corrections.jsonl`, then
`docker compose -p docsift-demo cp worker:/tmp/corrections.jsonl .`), or set `CORRECTIONS_ARCHIVE_PATH` in
`deploy.env` to a file on a volume mounted into the `maintenance` service so every reset appends them there first. The scheduled reset runs on the
clock (minute 0, every `DEMO_RESET_INTERVAL_H` hours when that divides 24), so restarts do not postpone it.
`STALE_AFTER_MIN` (default 30) is how long a queued or processing document may sit before the sweeper fails it. `RETENTION_MINUTES` (default 30) is how long a finished document (and its file) is kept; a purge runs every 5 minutes, spares documents waiting for review, and appends corrections to `CORRECTIONS_ARCHIVE_PATH` first when set. `0` disables it.

**When the cap trips:** `/status` returns `"status":"demo_paused"`, the UI shows the paused banner, and new uploads
get HTTP 503 `demo_paused` until the next UTC midnight (`resets_at`). Nothing needs doing. To resume sooner, raise
`DAILY_SPEND_CAP_USD` in `deploy.env` and run `./deploy.sh` (recreates the containers; data and spend history stay).
Check the provider's dashboard before raising it. Without an `ANTHROPIC_API_KEY`, uploads are accepted but
documents end as `failed` with a short reason.

**Two Celery containers:** `worker` processes documents at concurrency 1, and each attempt is stopped after 8 minutes.
`maintenance` hosts the beat scheduler and runs the stuck-document sweep, the purge and the demo reset, so a busy
worker cannot hold them up. Keep one `maintenance` replica; a second would run the schedule twice. Restarting
`worker` makes in-flight documents fail or be swept as stuck.

## 7. Rollback and teardown

```bash
# Take the demo offline but keep data:
docker compose -p docsift-demo stop                  # or: make down-demo (removes containers, keeps volumes)
# Remove the public route: delete /mnt/Data/Github/homelab/services/ingress/nginx/conf.d/docsift.conf, run
#   docker exec my_portfolio_nginx nginx -t && docker exec my_portfolio_nginx nginx -s reload
# and commit that in /mnt/Data/Github/homelab. Do this first if you suspect abuse.
# Remove everything INCLUDING the database and stored uploads (volumes pgdata, miniodata; this DELETES DATA):
docker compose -p docsift-demo down -v
```

Revoke or rotate the provider key if it may have leaked. Nothing else on the host is touched by these commands
(`-p docsift-demo` scopes them to this project). Never run `down -v` without meaning to delete the demo's data.

## 8. Uptime caveat

The demo lives on a self-hosted machine: it is down when that machine, its network, the ingress or the tunnel is
down, and a cold start takes about a minute. If the link will sit in proposals for weeks, consider a small VPS
(2 vCPU / 2 GB RAM) running the same compose file behind the same kind of tunnel; the footprint above fits.
