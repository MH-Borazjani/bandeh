# Directus Flow setup — step by step

> Simple English, B1 level. For the shop owner, not only for a developer.
> This guide sets up the two Flows in the Directus panel. The code for them
> is already in `main` (commit `faef7c1`). This guide does not change code.

## The idea in one line

Directus is the only dashboard. All logic lives in the shop code
(FastAPI + SQLAlchemy). A Directus Flow calls the code. The code does the
work. Directus shows the result.

A Flow is an automation in Directus: Trigger -> Steps -> Action.
Here the trigger is manual (you press a button), the step is a webhook
(a call to the shop), and the action is what the shop does.

## What the two Flows do

| Flow | What it does | Code endpoint it calls |
|---|---|---|
| 1. Mark shipped | Mark an order shipped or delivered, with a tracking code. Sends the tracking SMS only the first time. | `POST /internal/directus/orders/{order_id}/status` |
| 2. Reindex search | Rebuild the Meilisearch product index from Directus. | `POST /internal/directus/search/reindex` |

## Before you start

- [ ] The code is deployed. Check the live server runs commit `faef7c1` or
  later. We do not know what is deployed right now — check first, do not guess.
- [ ] You have the shop URL for this server, for example `https://genabay.ir`
  for site 1 and `https://genavehstocks.ir` for site 2.
- [ ] You can edit the server `.env` file and restart the web container.
- [ ] You can log in to the Directus panel for this server.

Do the steps below once per server. Site 1 and site 2 need their own secret
and their own Flows.

## Step 1. Make a secret

On the server, make a long random secret. Do not invent a short word.

```bash
openssl rand -hex 32
```

That prints a 64-character secret. Copy it. This is the only place it is
shown in full.

**Never put a real secret in git, in chat, or in a screenshot.** Only in
the server `.env` file and in the Directus Flow webhook header.

## Step 2. Add the secret to the server `.env`

Add one line to the server `.env` file (use your own secret, not this one):

```bash
DIRECTUS_FLOW_SECRET=<paste the long random secret here>
```

Then restart the web container so it reads the new value:

```bash
docker compose -f compose.prod.yaml restart web
```

## Step 3. Test the endpoints with curl (before you build the Flows)

Test from a computer that can reach the shop. Replace `{shop}` with the
shop URL, `{order_id}` with a real test order id, and `<secret>` with
your secret.

No secret set on the server? You must get **503**. That means the
endpoints are off. That is safe.

```bash
# 1. No secret header -> 401
curl -X POST "{shop}/internal/directus/search/reindex"

# 2. Wrong secret -> 401
curl -X POST "{shop}/internal/directus/search/reindex" \
  -H "X-Directus-Flow-Secret: wrong-secret"

# 3. Right secret -> 200, with indexed / deleted counts
curl -X POST "{shop}/internal/directus/search/reindex" \
  -H "X-Directus-Flow-Secret: <secret>"
```

For the order endpoint, use a test order that is `paid` (only a paid
order can become `shipped`):

```bash
curl -X POST "{shop}/internal/directus/orders/{order_id}/status" \
  -H "X-Directus-Flow-Secret: <secret>" \
  -H "Content-Type: application/json" \
  -d '{"status": "shipped", "tracking_code": "TRK-TEST-1"}'
```

You must get **200**, with `"status": "shipped"` and the tracking code
in the answer. Check the tracking SMS: it must fire only once for this
order. If you run the same call again with a new code, the order still
returns 200, but no second SMS is sent.

## Step 4. Create Flow 1 — Mark shipped

In the Directus panel, go to **Settings -> Flows -> Create Flow**.

- **Name:** Mark shipped
- **Trigger: Manual.** The trigger must be manual, with a form.
  - Form field 1: `order_id` — text. The order id (UUID).
  - Form field 2: `tracking_code` — text. The tracking code.
  - Form field 3: `status` — text, fixed value `shipped`.
    (For "delivered", run the same Flow with `delivered` instead.
    Do not make a second Flow for it.)
- **Operation: Webhook (Request URL).**
  - Method: `POST`
  - URL: `{shop}/internal/directus/orders/` plus the order id from the
    trigger form. Directus shows the trigger data in the panel — pick
    the `order_id` field from the form. Test it with a real order id
    before you save it.
  - Header: `X-Directus-Flow-Secret` — your secret from Step 1.
  - Body (JSON): `{"status": "shipped", "tracking_code": "<the tracking code from the form>"}`

**Do NOT use an "item update" trigger for this Flow.** An item-update
trigger fires on any edit to an order in Directus, with no form and no
clear tracking code. The manual trigger is the only safe one: you choose
the order and the code, then you press the button.

**Do NOT edit `orders.status` by hand in Directus.** That field is
read-only for a reason. Directus and the shop share one Postgres
database, so a direct edit changes the shop order but skips the code —
and the tracking SMS never fires. The Flow is the only path that
changes the status.

## Step 5. Create Flow 2 — Reindex search

In the Directus panel, go to **Settings -> Flows -> Create Flow**.

- **Name:** Reindex search
- **Trigger: Manual.** No form needed.
- **Operation: Webhook (Request URL).**
  - Method: `POST`
  - URL: `{shop}/internal/directus/search/reindex`
  - Header: `X-Directus-Flow-Secret` — the same secret.

Test it: change a product name in Directus, run the Flow, then search
for the new name on the site. The new name must appear.

Note: the shop also re-indexes every 5 minutes by itself. This Flow is
for "rebuild it now", not for normal use.

## Step 6. Test on one real order (site 1 only)

1. Take one test order that is `paid`.
2. Run Flow 1 with its order id and a test tracking code.
3. Check the order in Directus: status `shipped`, tracking code set.
4. Check the customer got one tracking SMS — only one.
5. Run Flow 1 again on the same order with a new code. The order still
   returns 200, but no second SMS must be sent.
6. Check `sms_log` in the database: one row, type `order_tracking`,
   status `sent`. If the status is `failed`, the SMS did not go out —
   check the server log for the warning "Tracking SMS failed". The
   order is still `shipped`; the SMS failure does not undo it.

## Site 2 note (genavehstocks.ir)

Site 2 has no Meli Payamak and no Zibal yet. Do NOT expect a real
tracking SMS there. The order will still mark `shipped`, and the SMS
will take the dev path. Confirm this on the server when you test it —
do not guess.

## If something goes wrong

| What you see | What it means | What to do |
|---|---|---|
| 503 on both endpoints | No secret is set on the server, or Meilisearch is down (reindex only). | Check `DIRECTUS_FLOW_SECRET` in `.env` and restart the web container. Check the search container is up. |
| 401 | The secret header is missing or wrong. | Check the secret in the Flow matches the secret in `.env`. One secret per server. |
| 404 on the order endpoint | The order id is wrong, or the order is on the other server. | Copy the order id from Directus again. Check you are on the right site. |
| 400 on the order endpoint | The order is not `paid` yet. Only `paid -> shipped` and `shipped -> delivered` are allowed. | Check the order status first. Do not force it. |
| 200 but no SMS | The SMS failed. | Check `sms_log` (status `failed`) and the server log warning. Check the Meli Payamak env vars and pattern code. Do not run the Flow again to "fix" it — the once-only guard means a second run sends no SMS. |
| Flow runs but nothing changes | The webhook URL or body is wrong. | Test the same call with curl (Step 3). Fix the Flow to match the curl call that worked. |

## After the Flows work — dead columns cleanup

The Directus `products` collection still has the old `stock` and
`reserved` columns. They do nothing: the shop reads stock from the
`product_stock` table, not from those columns. They should be removed
so nobody edits a field that does nothing.

**Order matters. Do it in this order, never the other way round:**

1. Deploy the code that stops asking Directus for `stock` and
   `reserved` (see `PATCHES.md`, patch 1). The shop already ignores
   those values, but the request list must be fixed first.
2. Deploy and test the shop: products still load, stock still shows.
3. Only then, in the Directus panel, remove the `stock` and `reserved`
   columns from the `products` collection.
4. Test again: products still load, stock still shows.

If step 2 fails, stop. Do not remove the columns.

## Follow-up (not in this branch)

- The same silent SMS failure exists in the staff admin path
  (`api/routes/admin.py`, two places). It should get the same log
  warning. That is a separate small change.
- Low-stock SMS, order-cancel stock release, and warehouse in/out are
  not in this branch. They need their own branch and migration.
