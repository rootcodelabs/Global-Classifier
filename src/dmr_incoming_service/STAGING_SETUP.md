# Setting up DMR in staging

These steps connect the Global Classifier (GC) to DMR in a staging environment. Once they're done, agencies can send chats to the GC and get the classification result back.

To learn how the service works and what it sends and receives, see [Readme.md](Readme.md).

The GC needs two containers on the `bykstack` network:

| Container | What it is | Where it comes from |
|---|---|---|
| `dmr-incoming-service` | Receives messages, classifies them and sends results back | This repo (`docker-compose.yml`) |
| `gc-dmr-agent` | The GC's DMR agent: connects to the DMR server, decrypts incoming messages and encrypts outgoing ones | The DMR repo's `dmr-agent` image. You add it to the staging deployment yourself (step 6). |

---

## 1. Before you start

Get these from the other teams first:

- [ ] **The GC registered in CentOps** as an agency, with:
  - an agent ID (its CentOps `clientId`, a UUID);
  - an RSA key pair. CentOps holds the public key. Keep the private key in your secret store, **never in the repo**.
- [ ] **The DMR server's WebSocket URL** for staging.
- [ ] **The `dmr-agent` image** for staging. Use the tag your team publishes, or build it in the DMR repo with `docker build -f apps/dmr-agent/Dockerfile -t dmr-agent:<tag> .`.
- [ ] **Agreement with the sending agencies on the result format** (see [Readme §7](Readme.md#7-outgoing-payload-gc--its-dmr-agent)). Their chatbot must recognise `event = "global-classifier-result"`, must not show that message to the end user, and must not send it back to the GC.

The GC also needs these already in place in staging:

- [ ] A deployed **production model**: `get-production-model-id` returns a row, and `triton-production-server` is up.
- [ ] Every agency that can be a classification result is in **`integrated_agencies` with `part_of_network = true`**. `/chats/classify` filters out every other agency.

---

## 2. Set `constants.ini`

Edit the staging `constants.ini`, section `[DSL]`:

```ini
GLOBAL_CLASSIFIER_DMR_AGENT=http://gc-dmr-agent:8077
GLOBAL_CLASSIFIER_DMR_AGENT_ID=<the GC's CentOps clientId>
GLOBAL_CLASSIFIER_DMR_SERVICE_TOKEN=<a random secret from: openssl rand -hex 32>
```
- `GLOBAL_CLASSIFIER_DMR_AGENT` must point to the agent's **service name and port** (step 6).
- `GLOBAL_CLASSIFIER_DMR_AGENT_ID` is empty in the repo on purpose. Set it in staging. While it's empty, the loop guard (which skips messages from the GC itself) is off, and the service logs `GLOBAL_CLASSIFIER_DMR_AGENT_ID is empty` at WARNING when it starts. If the value isn't a UUID (for example the placeholder above, left in), the service refuses to start with `... is not a UUID`.
- `GLOBAL_CLASSIFIER_DMR_SERVICE_TOKEN` protects the `/internal/dmr` DSLs in Ruuter private. Their `.guard` answers `401` unless the request carries this value in the `x-dmr-service-token` header, and the service sends it on every database call. **It's empty in the repo: set a random secret**, kept in your secret store (in Kubernetes, a Secret rendered into `constants.ini`), never committed. Anyone who knows it can read and change `dmr_incoming_messages` through ruuter-private. The service and Ruuter private must read the **same** `constants.ini`. With an empty value the service refuses to start, and the guard rejects every call. The service also refuses to start if the token is shorter than 32 characters or has characters other than letters, digits, `-` and `_`: the guard has no rate limit, and Ruuter pastes the token into the guard's expression, where a quote or `$` would break it. `openssl rand -hex 32` always passes. With a different value in each, every insert fails with `database call messages/insert returned HTTP 401` and DMR keeps redelivering.
- **The token appears in the Ruuter log.** Ruuter prints the guard, token included, in its `Loaded Guards` line at startup. Treat the ruuter-private log as sensitive: restrict who can read it, and don't paste it into tickets or chats. Run ruuter-private at INFO or above in staging and production, never DEBUG. If the log was shared, rotate the token ([step 11](#11-rotating-the-service-token)).
- Check that `GLOBAL_CLASSIFIER_RUUTER_PRIVATE` and `GLOBAL_CLASSIFIER_RUUTER_PUBLIC` are already correct. The service reaches the database through Ruuter private (`/internal/dmr/...`) and `/chats/classify` through Ruuter public. `GLOBAL_CLASSIFIER_RESQL` is used by Ruuter, not by the service.
- The service and Ruuter read `constants.ini` only at startup. If you change it later, restart them: `docker compose restart ruuter-private dmr-incoming-service`.
---
## 3. Run the database migration
The migration creates the `dmr_incoming_messages` table and its enum types (Liquibase changelog `global-classifier-script-v28-dmr-incoming-messages.sql`).

If this database already ran an earlier version of v28 (the enum values were renamed to UPPER_CASE before merge), Liquibase stops with a checksum error. Roll v28 back first (see [step 10](#10-rollback)), then run the migration.
```bash
./migrate.sh
```
`migrate.sh` uses the local database settings (`users_db`, user `postgres`). If the staging database is different, run Liquibase with the staging JDBC URL and credentials instead.
Check that the table exists:
```sql
SELECT count(*) FROM public.dmr_incoming_messages;
```
---
## 4. Deploy the Resql queries and the Ruuter DSLs
Deploy the latest `DSL/` folder:
- `DSL/Resql/global-classifier/POST/*dmr*.sql`: the six DMR queries. If staging already has an earlier version, note that `update-dmr-incoming-message.sql` changed: `senderKnown` is now a string (`"true"`, `"false"` or `""`), stored with `NULLIF(:senderKnown, '')::boolean`.
- `DSL/Ruuter.private/global-classifier/POST/internal/dmr/`: the seven DSLs the service uses for the database, and their `.guard` (the service token, step 2). Each DSL allowlists the `x-dmr-service-token` header, which Ruuter would otherwise drop before the guard runs. The service never calls Resql directly.
- **Remove** `DSL/Ruuter.public/global-classifier/POST/dmr/` if an earlier version of this branch deployed it there.
- `DSL/Ruuter.public/global-classifier/POST/chats/classify.yml`: with no production model, it now returns `503` instead of `500`.

Deploy these together with the service image from the same commit (step 5). The service calls the `/internal/dmr` DSLs on Ruuter private and sends `senderKnown` as a string, so an older service won't work with these files, and this service won't work with older ones.

Restart them so they load the new files (Ruuter reads the guard and `constants.ini` at startup):
```bash
docker compose restart resql ruuter-private ruuter-public
```
Ruuter takes about 30–40 s to start. Wait until `docker logs ruuter-private` shows `Started RuuterApplication`; before that, curl gets an empty reply. The `Loaded Guards` line just above it shows the token Ruuter loaded.

Then check the guard and one of the DSLs from the staging host (`docker-compose.yml` publishes Ruuter private on port `8088`; the Ruuter image has no `curl`). Without the token the answer is `401 {"response":"unauthorized"}`. With it, an unknown id answers `200 {"response":[]}`:
```bash
# without the token: 401
curl -s -X POST http://localhost:8088/global-classifier/internal/dmr/messages/get \
  -H "Content-Type: application/json" -d '{"messageId":"00000000-0000-4000-8000-000000000000"}'
# with the token: 200 {"response":[]}
curl -s -X POST http://localhost:8088/global-classifier/internal/dmr/messages/get \
  -H "Content-Type: application/json" -H "x-dmr-service-token: <GLOBAL_CLASSIFIER_DMR_SERVICE_TOKEN>" \
  -d '{"messageId":"00000000-0000-4000-8000-000000000000"}'
```
A `200` without the token means Ruuter didn't load the guard: check that `POST/internal/dmr/.guard` was deployed, and restart ruuter-private. A `401` **with** the right token means the DSL doesn't allowlist `x-dmr-service-token`, so Ruuter dropped it before the guard ran.

Network access: let only `dmr-incoming-service` (and the other calling services) reach ruuter-private's internal endpoints. In Kubernetes that's a NetworkPolicy. It can't filter by path, and the GUI also reaches ruuter-private, so also block `/global-classifier/internal/` at the public ingress.
---
## 5. Deploy `dmr-incoming-service`
The service is already defined in `docker-compose.yml`:
```bash
docker compose up -d --build dmr-incoming-service
```
Keep these as they are:
- **No published port.** `/dmr/incoming` has no authentication and trusts `senderId`. Only `gc-dmr-agent` may reach it, over `bykstack`.
- **One worker.** The `Dockerfile` already runs `--workers 1`. The sweeper and the duplicate guard live in the process, so don't scale it beyond **one replica**.
- **`constants.ini` mounted** at `/app/constants.ini` (read-only). It must be the **same file** Ruuter private reads, so both have the same `GLOBAL_CLASSIFIER_DMR_SERVICE_TOKEN`.
- **`restart: unless-stopped`**.

The defaults below are fine for staging. Change them only if you need to:

| Variable | Default |
|---|---|
| `DMR_STALE_AFTER_SECONDS` | `300` |
| `DMR_SWEEP_INTERVAL_SECONDS` | `60` |
| `DMR_DB_TIMEOUT` | `5` s per database call (Ruuter, then Resql) |
| `DMR_CLASSIFY_TIMEOUT` | `30` s |
| `DMR_AGENT_TIMEOUT` | `10` s |
| `DMR_AGENT_SEND_ATTEMPTS` | `3` |
| `DMR_RESEND_AFTER_SECONDS` | `120` |
| `DMR_RESPONSE_MAX_ATTEMPTS` | `5` |
| `DMR_PROCESS_WORKERS` | `8` (threads that classify and answer) |
| `DMR_QUEUE_WARN_AT` | `10 × DMR_PROCESS_WORKERS` (messages queued or in progress before a backlog WARNING) |

All variables are described in the [Readme, section 10](Readme.md#10-configuration).

---

## 6. Deploy the GC DMR agent

Add the agent to the staging compose file, or to an override file used only in staging:

```yaml
  gc-dmr-agent:
    container_name: gc-dmr-agent
    image: dmr-agent:<tag>
    env_file: dmr-agent.env              # AGENT_PRIVATE_KEY=..., from the secret store, not committed
    environment:
      - AGENT_ID=<the GC's CentOps clientId>   # same value as GLOBAL_CLASSIFIER_DMR_AGENT_ID
      - PORT=8077
      - DMR_SERVER_WEBSOCKET_URL=<staging DMR server URL>
      - OUTGOING_MESSAGE_ENDPOINT=http://dmr-incoming-service:8095/dmr/incoming
      - LOGGER_LOG_LEVELS=error,warn,log  # never debug: at debug the agent logs decrypted payloads
    restart: unless-stopped
    networks:
      - bykstack
```
```bash
docker compose up -d gc-dmr-agent
```
Check these:
- The service name `gc-dmr-agent` and port `8077` match `GLOBAL_CLASSIFIER_DMR_AGENT`.
- `AGENT_ID` is the same as `GLOBAL_CLASSIFIER_DMR_AGENT_ID`.
- `dmr-agent.env` is in `.gitignore`, or better, the key is injected from the secret store.
- Don't publish a port for the agent unless your setup needs one.

---

## 7. Change the shared services

These settings affect the existing classify flow too, not only DMR.

- [ ] **DataMapper rate limit.** `data-mapper` allows **30 requests a minute per client IP** by default, and all of Ruuter counts as one IP. Each classification makes one DataMapper call, so 30 a minute is the cap. Set `RATE_LIMIT_PER_MINUTE` on `data-mapper` to match the traffic you expect.
- [ ] **Ruuter private capacity.** Every database call of the service now goes through ruuter-private, including the insert before the ack, which DMR waits at most 2 s for. ruuter-private also serves the admin GUI. When the calls went through ruuter-public (which also runs every `/chats/classify`), with the compose limit of `cpus: "0.5"`, a local burst of 50 messages from 50 agencies raised the slowest ack from 0.2 s (direct Resql) to 1.5 s. That hasn't been measured again on ruuter-private. Give ruuter-private enough CPU in staging, and watch the ack time (step 8) under real traffic.
- [ ] **Ruuter logging the question.** Ruuter's `HttpHelper` logs every POST body at INFO (`REQUEST BODY: ...`), and that includes the question sent to `/chats/classify`. Lower that logger's level in the Ruuter configuration. `dmr-incoming-service` itself never logs message content.

---

## 8. Check that it works

1. **Both containers are running and healthy:**
   ```bash
   docker ps --filter name=dmr-incoming-service --filter name=gc-dmr-agent
   docker exec dmr-incoming-service curl -s http://localhost:8095/health
   ```
   The health check should return `{"status":"healthy","service":"dmr-incoming-service"}`.

2. **The agent is connected to DMR:**
   ```bash
   docker logs gc-dmr-agent
   ```
   Look for `Connected to DMR server` and the agent list being received.

3. **Send a test chat** from another staging agency's chatbot to the GC's agent ID. Then check:
   ```bash
   docker logs dmr-incoming-service
   ```
   You should see:
   ```
   DMR message <id> from <sender> accepted (chat <chat id>)
   DMR message <id>: CLASSIFIED, top agency <agency id>
   DMR message <id>: result CLASSIFIED to <sender> SENT
   ```

4. **Look at the row** (no content is stored):
   ```bash
   docker exec dmr-incoming-service curl -s http://localhost:8095/dmr/messages/<message id>
   ```
   Expect `status: CLASSIFIED`, `resultStatus: CLASSIFIED` and `responseStatus: SENT`. The database stores these in UPPER_CASE; the result message the agency receives spells the status in lowercase (`classified`).

5. **The sending agency got the result:** one message with `event = "global-classifier-result"`, and its `content` naming the agency.

Common problems:

| What you see | Likely cause |
|---|---|
| Nothing in the `dmr-incoming-service` logs | The agent's `OUTGOING_MESSAGE_ENDPOINT` is wrong, the agent isn't connected, or the containers aren't on the same network |
| `dmr-incoming-service` keeps restarting, log says `GLOBAL_CLASSIFIER_DMR_SERVICE_TOKEN in constants.ini is empty` | Set the token (step 2) |
| `dmr-incoming-service` keeps restarting, log says `GLOBAL_CLASSIFIER_DMR_SERVICE_TOKEN ... is shorter than 32 characters` or `... has characters other than ...` | Replace the token with one from `openssl rand -hex 32` ([step 11](#11-rotating-the-service-token)) |
| `DMR message ... not recorded, DMR will redeliver: database call messages/insert returned HTTP 401` | The service's token doesn't match the one Ruuter private loaded (both must read the same `constants.ini`; restart ruuter-private after changing it), or the DSL doesn't allowlist the `x-dmr-service-token` header. |
| `... not recorded ...` with `HTTP 500` or `timed out` | Ruuter private or Resql is down or slow, the `/internal/dmr` DSLs aren't deployed, or the migration (step 3) didn't run |
| `FAILED` "classify returned HTTP 503" | No production model is deployed |
| `FAILED` "classify returned HTTP 500" | Triton is down, or DataMapper is rate limiting (`429` in the `data-mapper` logs) |
| `responseStatus: FAILED` "HTTP 400: ..." | The agent rejected the payload. Check that the agent version matches the expected DTO. |
| `responseStatus: FAILED` "HTTP 500: ..." | The agent doesn't know the recipient. Check that the sender is registered in CentOps. |
| `FAILED` "waited too long in the queue" | Messages arrive faster than they're classified, so they waited in the queue past the limit (260 s by default) and were answered `failed` without classifying. Check the classifier and DataMapper (`429`), or raise `DMR_PROCESS_WORKERS`. |
| `responseStatus: PENDING` "GC DMR agent unreachable" | `GLOBAL_CLASSIFIER_DMR_AGENT` is wrong, or the agent is down. The sweeper sends the result again once the agent is back. |
| `classified` result, but `agencyId` is unknown to the agency | The agency IDs don't match between CentOps and the GC's `integrated_agencies` |

---

## 9. Monitoring and alerts

Alert on these ERROR log lines from `dmr-incoming-service`:

| Log line | Meaning |
|---|---|
| `stale DMR message ... marked FAILED` | A message was acked but never processed (for example, the service crashed). The sender got a `failed` result. |
| `... FAILED for good` | A result couldn't be delivered after every retry |
| `DMR sweeper failed` / `could not check for ...` | The sweeper's database call failed: Ruuter private or Resql is down, or an `/internal/dmr/messages/*` DSL is missing |
| `database call ... returned HTTP 401` | The service token doesn't match the one Ruuter private loaded, or the DSL doesn't allowlist `x-dmr-service-token`. Check that both read the same `constants.ini`, and restart ruuter-private after changing it. |
| `database call ... returned an unexpected body` | An `/internal/dmr` DSL answered 200 without a list of rows, so its version doesn't match the service's |

Watch these WARNING lines too:

| Log line | Meaning |
|---|---|
| `DMR process pool backlog: N messages waiting or in progress` | Messages are piling up faster than they're classified (logged once at `DMR_QUEUE_WARN_AT`, with an INFO `backlog cleared` when it drains) |
| `DMR message ... waited Ns in the queue` | A message was answered `failed` without classifying, because it waited too long. Its row has `error_reason = 'waited too long in the queue'`. |
| `the queue-wait limit is off` (at startup) | `DMR_STALE_AFTER_SECONDS` is too short for the timeouts. Fine for a quick test, not for staging. |
| `GLOBAL_CLASSIFIER_DMR_AGENT_ID is empty` (at startup) | The loop guard is off. Set the ID (step 2). |

A query for a dashboard:

```sql
SELECT status, result_status, response_status, error_reason, count(*)
FROM public.dmr_incoming_messages
WHERE received_at > now() - INTERVAL '1 day'
GROUP BY 1, 2, 3, 4
ORDER BY 5 DESC;
```

Also watch for a growing number of `response_status = 'PENDING'` rows. That means the agent or the DMR server is down.

Decide how long to keep rows in `dmr_incoming_messages`. The table holds chat IDs and routing data, but no message content.

---

## 10. Rollback

1. Stop the agent so no new messages arrive: `docker compose stop gc-dmr-agent`.
2. Stop the service: `docker compose stop dmr-incoming-service`.
3. Only if you need to remove the data too, roll back v28. It has two changesets, so roll back both (newest first):
   - `global-classifier-dmr-incoming-messages`: `DROP TABLE public.dmr_incoming_messages`;
   - `global-classifier-dmr-incoming-messages-enums`: `DROP TYPE` for `dmr_response_status`, `dmr_result_status`, `dmr_message_status` and `dmr_message_type`.

   With Liquibase that's `rollback-count 2`, if v28 is the last migration applied. Dropping the objects by hand also needs their two rows removed from `databasechangelog`, or a later `update` won't create them again.

To go back to an **earlier version of the service** instead, roll back its image and the `DSL/` files from step 4 together. An older service doesn't use the `/internal/dmr` DSLs and sends `senderKnown` as a boolean, which the current `update-dmr-incoming-message.sql` rejects, so every result would fail to be recorded.

The `classify.yml` change is safe to keep. It only changes the error code from `500` to `503` when there's no production model.

---

## 11. Rotating the service token

`GLOBAL_CLASSIFIER_DMR_SERVICE_TOKEN` never expires. Rotate it when a ruuter-private log was shared (the `Loaded Guards` line contains it), when `constants.ini` was exposed, when someone who knew it leaves, or on your team's regular schedule.

The service and Ruuter private read `constants.ini` only at startup, and both must have the same value. Between the two restarts, database calls get `401`. DMR then gets a `500` on its ack and redelivers, and the duplicate check skips anything already recorded, so no message is lost. Keep that window short.

1. Generate a new token:
   ```bash
   openssl rand -hex 32
   ```
2. Replace the value of `GLOBAL_CLASSIFIER_DMR_SERVICE_TOKEN` in your secret store, and so in the staging `constants.ini` (the one file that ruuter-private and dmr-incoming-service both mount).
3. Restart Ruuter private first, then the service:
   ```bash
   docker compose restart ruuter-private
   # wait until `docker logs ruuter-private` shows `Started RuuterApplication` (about 30–40 s)
   docker compose restart dmr-incoming-service
   ```
4. Check that the **old** token is refused and the new one works:
   ```bash
   # old token: 401
   curl -s -X POST http://localhost:8088/global-classifier/internal/dmr/messages/get \
     -H "Content-Type: application/json" -H "x-dmr-service-token: <old token>" \
     -d '{"messageId":"00000000-0000-4000-8000-000000000000"}'
   # new token: 200 {"response":[]}
   curl -s -X POST http://localhost:8088/global-classifier/internal/dmr/messages/get \
     -H "Content-Type: application/json" -H "x-dmr-service-token: <new token>" \
     -d '{"messageId":"00000000-0000-4000-8000-000000000000"}'
   ```
5. Check `docker logs dmr-incoming-service` for `returned HTTP 401`. If it's there, the service read a different `constants.ini` than Ruuter private, or it wasn't restarted.
6. Remove the old token from your shell history and anywhere you noted it.

The service token protects only the Ruuter door. Resql has no authentication, so if its port (`8082` in `docker-compose.yml`) can be reached from outside `bykstack`, the DMR queries can be called directly without any token. Make sure staging and production don't publish it.
