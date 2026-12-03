# Directus Flows — one dashboard, logic in code

## The idea

ALL logic lives in the shop code (FastAPI + SQLAlchemy). Directus is
only the shell that shows the data and triggers actions. Directus
holds no business logic.

- **Data** — Directus shows it: products, categories, settings,
  users, orders, order items, stock.
- **Logic** — the shop code does it: payments, stock reservations,
  order status, tracking SMS, search re-index.
- **Actions** — a Directus Flow (webhook) calls the shop, and the
  shop does the work. Directus displays the result.

This is why there is only one dashboard. The shop's own admin pages
stay for nothing except as a fallback; everyday control happens in
Directus.

> How to set the Flows up in the panel, step by step:
> see `docs/directus-flow-setup.md`.

## What lives in Directus

| Collection | What the admin sees | What the admin can change |
|---|---|---|
| `products`, `categories`, `site_settings`, `trust_badges`, `legal_pages`, `certification_badges`, `mcp_guide_sections` | Content | Everything (this is the CMS) |
| `users` | Phone, role, name, Google email | Role (customer / staff / admin dropdown). `google_sub` is hidden. |
| `orders` | Who bought, what, how much, status, tracking code | Nothing — all fields readonly. Status changes only via a Flow. |
| `order_items` | Product, quantity, frozen price | Nothing — frozen at order time. |
| `product_stock` | Stock and reserved per product | `stock` only. `reserved` is readonly (the shop manages it). |

Public access to `users`, `orders`, `order_items`, `product_stock`
is blocked (403). Only the Directus admin role sees them.

Directus and the shop share one Postgres database (see
`compose.prod.yaml`: Directus uses the same `database` service and
the same `POSTGRES_DB`). So `orders`, `order_items` and
`product_stock` are the same rows in both places. That is why a
direct edit in Directus changes the shop order — and why the Flow
must be the only path that changes the status (see below).

## The internal endpoints

`app/e-commerce/api/routes/internal.py` — prefix `/internal`:

- `POST /internal/directus/orders/{order_id}/status`
  Body: `{"status": "shipped" | "delivered", "tracking_code": "..."}`.
  Updates the order and, with the same guard as the staff admin
  endpoint, sends the tracking SMS ONLY the first time a tracking
  code is set (order had no code before, new status is `shipped`).
  If the SMS fails, the order still returns 200 — but the failure is
  written to the server log as a warning ("Tracking SMS failed") and
  the `sms_log` row is marked `failed`. Check both; do not run the
  Flow again to "fix" it, because the once-only guard means a second
  run sends no SMS.
- `POST /internal/directus/search/reindex`
  Rebuilds the Meilisearch products index from Directus (same as
  the staff admin endpoint and the 5-minute timer).

Auth is a shared secret, not a cookie and not a user session:

- Header: `X-Directus-Flow-Secret: <secret>`
- Secret: env var `DIRECTUS_FLOW_SECRET` (a long random string,
  per server, stored only in the server `.env`, never in git).
  See `.env.example` for the placeholder.
- No secret configured → 503 (the endpoints are off).
- Missing or wrong secret → 401. Compared in constant time.
- The secret is a `SecretStr` and is never logged.

## The Flows (set up in the Directus panel, per server)

1. **Mark shipped** — manual trigger with a form (order id +
   tracking code). The Flow calls
   `POST {shop}/internal/directus/orders/{id}/status` with the
   secret header. The shop updates the status and sends the SMS.
   The status field is readonly in Directus, so the Flow is the
   only path that changes it — editing the raw field can never
   skip the SMS.
   Do NOT use an "item update" trigger for this Flow. It fires on
   any edit to an order, with no form and no clear tracking code.
   Manual trigger only.
2. **Reindex search** — manual trigger. The Flow calls
   `POST {shop}/internal/directus/search/reindex` with the secret
   header. The shop rebuilds the Meilisearch index.

Why a Flow instead of editing the field directly: editing the
`status` field in Directus writes the database and skips the shop
code, so the tracking SMS would never fire. The Flow calls the
shop, the shop does the work, Directus shows the result. Data and
action stay in sync.

## Dead columns in Directus products

The `products` collection in Directus still has the old `stock` and
`reserved` columns. They are dead: the shop reads stock from the
`product_stock` table, not from them (`_product_row()` in
`integrations/directus_client.py` sets both to 0 and
`stock_service.attach_stock` overwrites them).

Do not remove those columns from Directus until the code stops
asking Directus for them. The request list `PRODUCT_READ_FIELDS`
in `integrations/directus_client.py` still includes `stock` and
`reserved` — remove them there first, deploy, test that products
still load, and only then remove the columns in the Directus panel.

## Tests

`tests/check_internal_directus.py` (9 checks, in-memory SQLite,
mocked SMS panel): 503 with no secret, 401 on missing/wrong
secret, 404 on unknown order, mark-shipped happy path (200 + one
tracking SMS), once-only SMS guard (second ship: no SMS; order
with a preset code: no SMS), reindex 503 when Meilisearch is
unconfigured, and SMS failure (200 + order shipped + one
`sms_log` row marked `failed`). Full suite green
(`tests/test_checks_runner.py`).
