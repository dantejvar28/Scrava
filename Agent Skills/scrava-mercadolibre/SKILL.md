---
name: scrava-mercadolibre
description: Use this skill whenever Scrava reads data from Mercado Libre (publications, catalog, costs, promotions/rebates, shipping, orders or Product Ads). Covers how to use scrava_core/integrations/mercadolibre, accounts and credentials, pagination, error handling, promotion semantics and the API pitfalls already verified against the real API.
---

# Skill: Mercado Libre integration in Scrava

`scrava_core/integrations/mercadolibre/` is a **read-only** client for the Mercado Libre API. It never creates, edits or pauses anything: no publications, no prices, no orders.

## Golden rules

1. **Never call `api.mercadolibre.com` with `requests`/`urllib` from pages, operations or other modules.** Go through `scrava_core.integrations.mercadolibre`.
2. **Never reinvent auth.** The module resolves the `refresh_token`, renews the `access_token` (6 h) and caches it in `Data/meli_tokens.json`.
3. **Reuse one client per account per process** (`meli.get_client(account=...)`) instead of building a new one per function call.
4. Every public function returns a `pd.DataFrame` and accepts `columns` / `exclude`.
5. If the endpoint you need does not exist yet, add it to the right submodule (see "Adding a new endpoint"), not inside the consumer.

## Quick start

```python
import scrava_core.integrations.mercadolibre as meli

df = meli.search_publications(account="HP", status="active")
print(meli.available_columns(df))

costos = meli.get_publication_costs("MLA123456789", account="HP")
```

In long processes, build the client once and pass it down:

```python
from scrava_core.integrations.mercadolibre import MercadoLibreClient
import scrava_core.integrations.mercadolibre as meli

hp = MercadoLibreClient("HP")
pubs = meli.search_publications(client=hp, status="active", columns=["ITEM_ID", "price", "category_id"])
promos = meli.get_rebates_by_publication(client=hp, include_candidates=True)
```

Direct calls are allowed for endpoints the module does not wrap yet:

```python
client = meli.get_client(account="DMAKER")
payload = client.get("/items/MLA123456789/price_to_win", {"version": "v2"})
```

## Accounts and credentials

| Account | Variables | Notes |
|---|---|---|
| `HP` | `HP_CLIENT_ID`, `HP_CLIENT_SECRET`, `HP_REFRESH_TOKEN` | Default account |
| `DMAKER` | `DMAKER_CLIENT_ID`, `DMAKER_CLIENT_SECRET`, `DMAKER_REFRESH_TOKEN` | |

- Credentials live in `LoginDB/Meli_Credentials.env` (git-ignored). Precedence: file value, then process env. An empty value in the file does not override the env.
- Token cache: `Data/meli_tokens.json`. Do not edit it manually.
- Add an account without touching `config.py`:

```python
meli.register_account("MOCKING", "MOCKING_CLIENT_ID", "MOCKING_CLIENT_SECRET", "MOCKING_REFRESH_TOKEN")
meli.reload_credentials()          # after editing the .env with the process already running
meli.credentials_source("HP_CLIENT_ID")   # 'archivo' | 'entorno' | None
meli.available_accounts()
```

`account=` is case-insensitive (`hp`, `DMaker` → `HP`, `DMAKER`).

## Public API by area

### Publications (items)

| Function | What it does |
|---|---|
| `search_publications(...)` | Main entry point: seller items with detail and flattened attributes |
| `search_publication_ids(...)` | Only IDs (`ITEM_ID`, `PUBLICATION_TOTAL`) |
| `get_publications(item_ids, ...)` | Detail for known IDs (multiget, 20 ids per call) |
| `get_publication(item_id, ...)` | One item |
| `get_publication_attributes(...)` | Long format: one row per attribute |
| `get_publication_variations(...)` | One row per variation |
| `get_publication_descriptions(...)`, `get_publication_status_summary(...)` | Descriptions / status counts |
| `get_catalog_product_ids_from_publications(...)` | Item → `catalog_product_id` |
| `get_account_info(...)` | `/users/me` (`USER_ID`, `NICKNAME`, `SITE_ID`) |

`search_publications` filters: `status` (`active`, `paused`, `closed`, `pending`, ...), `tags`, `labels`, `listing_type`, `orders`, `sku`, `seller_sku`, `extra_params`, `include_attributes` (default `True`), `max_results`, `limit`, `pagination`.

### Catalog and categories

`search_catalog_products`, `get_catalog_product`, `get_catalog_products`, `get_catalog_products_from_publications`, `get_catalog_product_attributes`, `get_category_attributes`, `get_attribute_values`, `get_categories`, `get_sites`.

### Costs, promotions and shipping (`fees.py`)

| Function | Notes |
|---|---|
| `get_listing_prices(price, site_id=, listing_type_id=, category_id=)` | Fee depends on **price + listing type + category**; a wrong category returns HTTP 400 |
| `get_publication_costs(publication)` | Shortcut: accepts an item id or a `/items` dict |
| `get_seller_promotions(...)` | Campaigns of the seller (`PROMOTION_ID`, `TYPE`, `STATUS`, `NAME`, dates, `benefits`) |
| `get_promotion_items(promotion_id, promotion_type=, status=)` | Item offers inside a campaign (optional `status=None` to include `candidate`) |
| `get_rebates_by_publication(..., include_types=COFUNDED_PROMOTION_TYPES, include_candidates=False)` | All campaigns resolved per item, one row per (item, campaign). `include_types` filters campaign types (default: the co-funded ones); `include_candidates=True` also returns `candidate` rows |
| `estimate_shipping_cost(item=..., ...)` | Estimate via `/users/{id}/shipping_options/free` (ME2) |
| `get_item_shipping_options(item_id, zip_code)` | Per-item quote via `/items/{id}/shipping_options`; **use this for ME1** |

### Catalog competition (`catalog.py`)

`get_price_to_win(item_id)`, `get_catalog_competition(item_ids)`, `catalog_product_url(catalog_product_id, item_permalink=, site_id=)`.

`price_to_win` only makes sense for `catalog_listing=True`; for other items the payload comes with `price_to_win=null`.

### Sales (`orders.py`)

`search_orders(date_from=, date_to=, status="paid")`, `get_sales_by_sku(...)`, `get_order_items(...)`.

`get_sales_by_sku` aggregates **all items sharing the SKU**, not per publication.

### Product Ads (`ads.py`)

`get_advertisers(product_id="PADS")`, `get_product_ads_metrics(item_ids, date_from, date_to)`.

If the account has no Mercado Ads enabled, the advertiser list is empty and metrics come back `0`, not an error.

## DataFrame conventions

- `columns` / `exclude` filter the output (case-insensitive): `meli.select_columns(df, columns=["ITEM_ID", "price"])`.
- `meli.available_columns(df)` lists what the frame has.
- `meli.normalize_id_list(value)` accepts one id, `"MLA1,MLA2"`, a list or a pandas Series.
- Long fan-outs (`progress=callback`) accept `progress(fetched, total)`.

## Pagination and limits

| Limit | Value |
|---|---|
| `/users/{id}/items/search` page size | 100 |
| Offset paging reliable limit | 1000 items; `pagination="auto"` switches to `scroll_id` beyond that |
| Scroll page size | 50 (`limit=100` with `search_type=scan` can return HTTP 500) |
| `/items` multiget | 20 ids per call |
| Promotion items | 50 per page, cursor `paging.searchAfter` (not `offset`) |

`pagination` accepts `"auto"` (default), `"offset"` or `"scroll"`.

## Errors and retries

```
MercadoLibreError(RuntimeError)
  ├── MercadoLibreHTTPError          # status_code, path, payload
  │     └── MercadoLibreRateLimitError   # HTTP 429
MercadoLibreAuthError(RuntimeError)  # does NOT inherit from MercadoLibreError
```

- Retries: 429, 500, 502, 503, 504 and network errors, exponential backoff with jitter.
- HTTP 401: renews the token and retries once.
- HTTP 403 / 404: **no retry**, the error propagates.
- `except MercadoLibreError` does **not** catch `MercadoLibreAuthError`: handle it separately.
- Query params `None`, `""` and `[]` are dropped; `0` and `False` are sent.

## Promotion semantics (read this before touching promotions)

### Endpoints

| Endpoint | Returns |
|---|---|
| `GET /seller-promotions/users/{USER_ID}?app_version=v2` | Seller campaigns (id, type, status, dates, name, benefits) |
| `GET /seller-promotions/promotions/{ID}/items?promotion_type=...&app_version=v2` | Item offers inside a campaign (paged by `searchAfter`) |
| `GET /seller-promotions/items/{ITEM_ID}?app_version=v2` | **All campaigns of one item**, including `boosted_offer` fields |

- Headers: only `version: v2` plus the `app_version=v2` query. Sending `X-Client-Id` / `X-Caller-Id` to the classic API produces `Invalid caller.id.` (HTTP 403).
- `/items/{ITEM_ID}/promotions` **does not exist** (HTTP 404). Do not use it.
- The promotions scope is `urn:ml:mktp:offers:/read-only`. If you see HTTP 403 on these endpoints, enable/confirm that scope in the developer panel and then renew the token (the cached one keeps the old scopes). A 403 here is a token/scope state, not a permanent limitation of the app.
- If the account has no active campaigns, `get_seller_promotions` returns an empty frame and the rebate fields stay `null` — that is a valid result, not an error.

### Statuses

| Level | Values |
|---|---|
| Campaign | `pending`, `started`, `finished` |
| Item offer | `candidate`, `pending`, `started`, `finished` |

- `candidate`: eligible, not joined → **does not apply**.
- `pending`: approved and scheduled (future start).
- `started`: applying now.

### What the numbers mean

- `meli_percentage` / `seller_percentage`: share of the discount each side funds, **over `original_price`**.
- `price`: price already discounted inside the campaign.
- The API returns percentages **rounded to one decimal**, so `% × original_price` is only an approximation of the money amount (typically ±1%).
- The exact money ("Mercado Libre descuenta $X en tus cargos por venta") is **not** in the API. It comes from the seller's own Excel export of the Promotions Center: sheet `Promociones`, column **K** (`SALE_FEE`). Join by `ITEM_ID` + `PROMO_ID`.
- That amount is **computed on price, applied to the sale fee**: it reduces the commission but is not a percentage of the commission. Observed in Nov-2026 exports: 5% of the final price for `COFINANCED`, 6% for `ON_DEMAND`, with a per-item cap around `$85.770` (ARS).

### Types and UI groups

| UI group | API `type` | Meli contributes |
|---|---|---|
| Con aporte de Mercado Libre | `SMART`, `SMART_LIGHTNING`, `PRICE_MATCHING`, `PRICE_MATCHING_MELI_ALL`, `MARKETPLACE_CAMPAIGN` | yes |
| Cyber Monday / Black Friday / traditional | `DEAL` | no |
| Oferta relámpago | `LIGHTNING` | no |
| Oferta del día | `DOD` | no |
| Pre-acordado / asesor | `PRE_NEGOTIATED` | yes |
| Descuento por volumen | `VOLUME` | yes |
| Liquidación stock Full | `UNHEALTHY_STOCK` | yes |
| Campaña del vendedor | `SELLER_CAMPAIGN` | no |

UI names ("Cyber Monday", "Lo mejor de todos los días") are labels, not API campaign names: the real `name` is internal (e.g. `MKP T1 CYBER MONDAY NOV`). Identify a campaign by `type` + dates + id.

### Extra discount (boost)

`boosted_offer`, `discount_meli_boosted_percentage`, `discount_meli_boost_amount`, `total_price_for_boosted_offer` only appear when Meli adds an **extra** discount on top of the co-funding. Affected types: `DEAL`, `PRICE_DISCOUNT`, `PRE_NEGOTIATED`, `SMART`, `PRICE_MATCHING`, `LIGHTNING` (item level). Do not confuse it with the normal Meli contribution.

### Dates

`DEAL`, `DOD` and `LIGHTNING` item offers **do not include `start_date` / `finish_date`**. `get_rebates_by_publication` inherits them from the campaign, so `desde` / `hasta` are always filled.

### JSON output hygiene

Any JSON column built from these frames must be sanitized: `NaN` / `NaT` become `null` (`json.dumps(..., allow_nan=False)`). `NaN` is not valid JSON and Power Query (`Json.Document`) fails the whole row, making the promotions silently disappear.

## Consumption in the project

- `acme_profile/operations/meli_publications_costs.py` is the reference consumer: 27-column report (`REPORT_COLUMNS`), promotions JSON in `ACTIVE_PROMOS`, upsert into `MELI_API_DATA_PRODUCTS`.
- Flags of `meli_publications_costs` (all optional; the plain `python -m acme_profile.operations.meli_publications_costs` run works): `--account`, `--limit`, `--all-status`, `--no-shipping`, `--no-catalog`, `--no-sales`, `--no-ads`, `--sales-from`, `--sales-to`, `--me1-zip-code`, `--show`.
- Output contract: `Docs/Integraciones/mercadolibre.md`; behaviour notes and the cost/promotions report history in `Docs/Cambios/23-10-2026/meli-publication-costs.md`. Module reference: `Docs/Modulos/Modules.md` (section `MercadoLibreIntegration`).
- `scrava_core/integrations/mercadolibre/` layout: `config.py`, `auth.py`, `client.py`, `publications.py`, `products.py`, `catalog.py`, `fees.py`, `orders.py`, `ads.py`, `frames.py`, `__init__.py`.

## Adding a new endpoint

1. Add the function to the matching submodule (`publications.py`, `fees.py`, `orders.py`, `ads.py`, `catalog.py`, `products.py`); keep the file order imports → constants → private helpers → public API.
2. Add the flattener to `frames.py` and a `*_COLUMNS` tuple if the output has a fixed shape.
3. Export it in `__init__.py` (import alias + `__all__`).
4. Document the endpoint, parameters and verified quirks in the docstring.
5. Add a unit test in `UnitTests/` using a fake client (`Client` with a `get` method) — never hit the real API in tests.

## Checklist

- [ ] No direct HTTP calls outside `scrava_core/integrations/mercadolibre`.
- [ ] Client reused per account/process; `account=` or `client=` passed explicitly.
- [ ] Pagination handled (`max_results`, `progress`) for seller-wide queries.
- [ ] `MercadoLibreAuthError` handled separately from `MercadoLibreError`.
- [ ] Promotions: candidates (`candidate`) are not treated as participating.
- [ ] JSON columns sanitized (`NaN` → `null`).
- [ ] `columns` / `exclude` used to keep DataFrames small.
- [ ] Unit test added or updated with a fake client.
