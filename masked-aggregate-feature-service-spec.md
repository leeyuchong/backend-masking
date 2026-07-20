# Privacy-Masked Aggregate Feature Services — Architecture Specification

**Status:** Design checkpoint (pre-implementation)
**Date:** 2026-06-28
**Purpose:** Capture the problem, the rejected approach and why, the two candidate solutions, the recommended solution, and a complete architecture for it. Written so a reader with no prior context can understand both the problem and the design, and so it can be handed to another engineer/agent to implement.

---

## 0. Glossary (for readers with no context)

- **ArcGIS Portal / Enterprise** — the platform that hosts a catalog of geospatial "items" (layers, maps) and manages users, groups, and authentication.
- **Feature Service / Feature Layer** — a queryable REST endpoint that serves geographic features (geometry + attributes). The ArcGIS JS SDK builds a map layer from one.
- **JS SDK app** — our browser application, built on the ArcGIS Maps SDK for JavaScript. It lists layers from Portal, lets the user pick one, and queries it for display.
- **Portal item** — a catalog record in Portal: a title, a URL pointer, and a sharing setting (which group can see it). It is **not** the data; it is a pointer to a service.
- **Portal group** — the access-control unit. Items are shared to groups; only members see the item.
- **Small-cell suppression / masking** — replacing a count below a threshold (e.g. `< 5`) with the literal string `"<5"` so individuals cannot be re-identified.
- **`where` clause** — the SQL-like filter the SDK sends to a feature service when the user filters.

---

## 1. Problem statement and requirements

### 1.1 Context

We hold sensitive, person-level point data in a database. We want to publish **aggregated** views of it (counts per postal code, broken down by attributes such as level and gender) as map layers in our JS SDK app. Because the counts can be small enough to re-identify individuals, any count below a threshold must be **masked** (shown as `"<5"`).

### 1.2 The hard requirement that shapes everything

Users apply **attribute filters that change which records are counted** (e.g. "only gender = F", "only level S1–S3", "only dates after 2026-01-01"). The masking must reflect the *filtered* population. Therefore the pipeline order is fixed and non-negotiable:

> **filter → aggregate → mask** — in that order, computed **per request**.

Masking must be the **last** operation: once a cell is masked to `"<5"` it can no longer be re-aggregated (`"<5" + "<5"` is not addable). And filtering must happen on **raw rows before aggregation**, because filtering on the aggregated output is a different, wrong computation.

### 1.3 Requirements

**Functional**
- F1. Aggregate person-level rows into per-postal-code counts, with per-attribute breakdowns.
- F2. Apply user-supplied attribute filters to the **raw** rows before aggregating.
- F3. Mask any count below the threshold (default `< 5`) as `"<5"`, as the final step.
- F4. Return one geometry per aggregation group (one point per postal code) for map rendering.

**User experience**
- U1. The masked dataset must appear in the app's layer picker, which is populated by **querying Portal** for the layers the user can see.
- U2. When selected, it must behave like a normal feature layer: added to the map, queried, filtered, popups, attribute table.
- U3. The user should not be able to tell it apart from an ordinary hosted feature layer.

**Security**
- S1. Raw person-level data and raw (unmasked) counts must **never** be reachable by any user, by any request, including hand-crafted requests against the endpoint.
- S2. Access is governed by **Portal group membership**. A non-member must be able to neither see nor query the dataset. This must be enforced **per request**, not merely by hiding the item — a leaked URL must remain inaccessible to non-members.
- S3. Filters must not allow SQL injection.
- S4. (Statistical) Per-cell `<5` masking is vulnerable to **differencing attacks** (run a filter, run it again with one more condition, subtract). The system must additionally enforce a minimum-population rule or complementary suppression.

**Operational**
- O1. Multiple datasets, with different audiences (different groups), schemas, and filter shapes.
- O2. Maintainable as datasets grow — adding a dataset should not require duplicating logic.

---

## 2. Why the SQL database-view approach cannot work

**What was attempted:** Create a database view (ArcGIS "Create Database View") that does `GROUP BY postal_code` with `SUM(CASE ...)` counts and a `CASE WHEN count < 5 THEN '<5'` mask, then publish that view as a feature layer. The intent was that user filters would run against the original table and the masking/aggregation would apply "dynamically."

**Why it fails — fundamentally, not fixably:**

1. **A view definition is frozen at creation time.** It is not parameterized per user. There is no injection point where a per-user filter value is spliced into the view's *interior* `WHERE`.

2. **The SDK's filter wraps *around* the view.** When the SDK sends a `where` clause, the platform executes `SELECT * FROM (the_view) WHERE <user_filter>`. So the user filter lands as an **outer** predicate on the view's **already-aggregated, already-masked** output. This is *filter-after-mask* — the exact inverse of the requirement (F2/F3).

3. **The outer filter can only reference output columns.** After `GROUP BY`, the raw `level` / `gender` / `date` columns no longer exist in the output — only `postal_code` and the masked counts do. So users cannot even filter on the attributes they need to, unless the raw rows are exposed (which violates S1).

4. **Masking cannot be pushed earlier.** Because `"<5"` is not numerically combinable, you cannot pre-mask finely and re-sum later. Masking must be last, which a static view cannot make conditional on a live filter.

5. **Aggregate push-down tricks don't do what they appear to.** A predicate like `WHERE MIN(date) > '2026-01-01'` does **not** keep records after that date and recount — it drops any postal code whose *earliest* record is after the date, returning surviving groups with their **full, unfiltered** counts. This is a whole-group filter, not a per-record filter.

6. **Publishing the view exposes its output regardless of filters.** With no filter, the user sees the full aggregate; with a filter, a subset of the same precomputed rows. Either the counts are unmasked (violates S1) or they are masked-and-frozen (violates F2). A single feature layer **cannot** be both record-level-filterable and count-hiding — those are the same capability viewed from two sides.

7. **Item sharing is not access control.** Sharing the published item to a group controls who *sees the item card*; it does not stop a non-member (or anyone with the URL) from querying the underlying service endpoint (violates S2).

8. **(Secondary, encountered in practice)** A view with a *derived* geometry column on an Esri ST_Geometry SQLite/enterprise store fails to register its spatial reference, producing "incompatible coordinate references" errors. This is a symptom; the blocker above is the root cause.

**Conclusion:** `filter → aggregate → mask` must execute **per request, server-side, in that order**, with the raw data reachable only by the server. No static view can host any of those three as a function of live user input. The solution must be a server-side compute endpoint.

---

## 3. Candidate approaches

Both candidates share the same core: a **server-side compute endpoint on AWS** owns the pipeline; the raw data lives only in AWS under a service credential; the filter runs before the mask; only masked output is ever serialized.

### Approach A — Custom Feature Service on AWS, registered as a Portal item

Implement enough of the ArcGIS REST **Feature Service** contract (service/layer metadata + `/query`) behind **API Gateway + Lambda**, then register that service URL as a **Portal item**. To the SDK and the user it *is* a feature layer: it appears in the picker, is selectable, and answers queries like a hosted layer. Internally, the `/query` handler runs `filter → aggregate → mask` against the AWS-only raw data.

- **Pros:** Portal-native — sits in the layer list as a peer, indistinguishable in-app (U1–U3 fully met). Geometry is hand-built into the response, sidestepping ST_Geometry registration entirely.
- **Cons:** Must implement the REST contract surface (metadata + query + pagination). Must whitelist/parameterize the incoming filter.

### Approach B — App calls Lambda directly, renders masked GeoJSON client-side

The app keeps its own filter UI. On "apply", it calls a Lambda directly (filter as JSON, not as a feature `where`). The Lambda runs the identical `filter → aggregate → mask` and returns GeoJSON / an Esri FeatureSet. The app renders it as a **client-side** `FeatureLayer` (in-memory feature collection) or `GraphicsLayer`.

- **Pros:** Much less code (no REST contract, no metadata endpoints, no pagination semantics). Full control over the filter contract. Same masking guarantee as A.
- **Cons:** The layer is **not a Portal item**. It never appears in the Portal-driven picker; it is app-embedded. This breaks U1 — the discovery flow would have to special-case it.

---

## 4. Recommendation — Approach A

The decisive factor is the app's discovery workflow (U1): **the app enumerates layers from Portal, the user picks one, and it is queried like any other.** For the masked dataset to live inside that flow without a special case, it must **be a Portal item that responds to `/query` like a real layer** — and only Approach A produces that. Approach B can match the on-map experience but cannot sit in the Portal list as a peer; it would force branching the selection logic and admitting the layer is special, contradicting U1–U3.

The cost of A (implementing the REST spec surface) is real but bounded and well-understood; the masking guarantee and per-request auth are identical to B. The integration benefit is worth the extra surface.

> If a future requirement drops U1 (the dataset only ever lives inside our own app and never needs to be a Portal-listed peer), Approach B becomes attractive for its lower build cost. That is the only condition under which to revisit.

---

## 5. Architecture for Approach A

### 5.1 Components

| Component | Role | Shared or per-dataset |
|---|---|---|
| **JS SDK app** | Lists items from Portal, renders picker, builds `FeatureLayer` from chosen item, sends filtered queries with the user's token. | — (client) |
| **ArcGIS Portal** | Catalog (discovery) **and** the authentication source of truth (validates tokens, owns group membership). | Shared |
| **API Gateway** | Single HTTP front door. Hosts per-service routes; dispatches to authorizer and compute. | Shared |
| **Lambda authorizer** | Validates the caller's Portal token against Portal and checks required group membership. Generic; the group to require is config. | Shared |
| **Compute Lambda(s)** | Runs `filter → aggregate → mask` and builds the FeatureSet. Split by **computation type**, parameterized by the registry — **not** one per dataset. | Per computation type |
| **Dataset registry** | Internal config mapping each dataset to its table, fields, mask rule, required group, and compute type. Single source of truth. | Shared store, per-dataset entries |
| **RDS + PostGIS** (or ST-capable store) | Holds the raw person-level data. Reachable only by compute Lambdas. | Shared instance, per-table grants |
| **RDS Proxy** | Connection pooling between Lambdas and RDS. | Shared |
| **Secrets Manager** | Stores per-Lambda, least-privilege DB credentials. | Shared |

### 5.2 The two "registrations" — do not confuse them

There are **two independent records** that a dataset exists; they answer different questions and live in different places:

- **Portal item** — answers *"what can the user discover and address?"* Contains only a URL, a title, and a sharing setting (the group). Portal is a discovery catalog. It does **not** know table names, schema, filter fields, mask rules, or SRIDs.
- **Dataset registry** (AWS-side) — answers *"when a request arrives, what should the server actually do?"* Contains the execution spec: source table, filterable fields, group-by, mask rule, required group, compute type. Portal never sees it; the user never sees it.

Keeping the table names, schema, and masking logic off the platform the user touches is itself part of satisfying S1.

### 5.3 Serving multiple datasets

- **One Feature Service per *unrelated* dataset → one Portal item each → shared to its own group.** Each appears as its own card in the picker. (Do **not** bundle unrelated datasets as multiple layers under one service: the SDK renders a multi-layer service as a single group-layer item with shared, all-or-nothing item sharing — fine for facets of one dataset, wrong for unrelated datasets with different audiences.)
- **One API Gateway**, with **per-service routes** (e.g. `/datasetA/FeatureServer`, `/datasetB/FeatureServer`). Portal sees distinct service URLs; they all resolve to one gateway.
- **One shared authorizer** on all routes. The only per-dataset variable — *which group to require* — is read from the registry, not hardcoded.
- **Compute Lambdas split by computation type, not dataset.** A single "filter → group-by → count → mask" handler serves every dataset whose query fits that shape. A geometric-aggregation handler (centroids/dissolve) is a different shape and earns its own function. Adding a dataset that fits an existing pattern is **config-only**: a registry entry + a Portal item + a route — zero new code.
- **Shared RDS via RDS Proxy**, with **per-Lambda least-privilege DB users** (Compute A's DB user can read only dataset A's table). Connection pooling prevents Lambda concurrency from exhausting the DB connection limit.

> **Service/item count is driven by audience. Lambda count is driven by computation type.** These two counts are decoupled — API Gateway path-routing lets several services be backed by one parameterized function, or one service's compute be split, without Portal or the picker noticing.

### 5.4 REST endpoints (the contract the SDK expects)

For each dataset (illustrated for `datasetB`, layer index `0`):

- `GET /datasetB/FeatureServer?f=json` — **service root.** Returns metadata including a `layers` array (id, name, geometryType). Portal reads this at registration; the SDK reads it to discover layers.
- `GET /datasetB/FeatureServer/0?f=json` — **layer metadata.** Returns `fields`, `geometryType` (`esriGeometryPoint`), `objectIdField`, `spatialReference`, `capabilities: "Query"`, `extent`, `maxRecordCount`. The SDK builds the attribute table, popups, and `outFields` from this.
- `GET|POST /datasetB/FeatureServer/0/query` — **the workhorse.** Accepts `where`, `outFields`, `returnGeometry`, `returnCountOnly`, `returnIdsOnly`, `resultOffset`, `resultRecordCount`, `outSR`, `f=json`. Returns a standard FeatureSet: `{ objectIdFieldName, geometryType, spatialReference, fields, features: [{ attributes, geometry }] }`.

**Gating policy:** leave the **metadata** endpoints open (they expose only field definitions — no counts), so Portal registration is frictionless. Gate only **`/query`**, where the data lives. (If security requires gating metadata too, register the item while authenticated and accept the friction; the data boundary is unchanged either way.)

**Geometry:** because the FeatureSet is hand-built, geometry is emitted directly as `{ "x": ..., "y": ..., "spatialReference": { "wkid": 3414 } }` per postal code. This sidesteps all ST_Geometry view-registration problems. (`3414` = SVY21 / Singapore TM — substitute the actual SRID.)

### 5.5 The dataset registry — shape and readers

One object per dataset. Example entry:

```json
{
  "datasetB": {
    "computeType": "count-mask-aggregate",
    "serviceName": "facility_aggregates",
    "sourceTable": "facility_counts",
    "geometry": { "column": "shape", "type": "point", "srid": 3414 },
    "objectIdField": "OBJECTID",
    "filterableFields": {
      "level":  { "type": "string", "values": ["S1","S2","S3","S4","S5"] },
      "gender": { "type": "string", "values": ["M","F"] },
      "date":   { "type": "date" }
    },
    "groupBy": "postal_code",
    "maskRule": { "threshold": 5, "maskValue": "<5" },
    "minPopulation": 5,
    "requiredGroup": "portal-group-id-B",
    "outputFields": ["postal_code", "display_count"]
  }
}
```

Notes on key fields:
- `computeType` — names which compute handler serves this dataset. The route/dispatcher uses it to bind dataset → handler, so the binding is also config (not code).
- `filterableFields` — a **whitelist with allowed values**. The handler maps an incoming filter to a **parameterized** query only if the field is listed; arbitrary `where` strings are never concatenated into SQL (satisfies S3).
- `requiredGroup` — the one field that mirrors Portal (the item is shared to this same group). The duplication is intentional: it is the "two gates" design (see 5.6).
- `minPopulation` — enforces the differencing-attack defense (S4): refuse/suppress when the filtered group is too small to mask safely.

**Three readers, one source of truth:**
1. The **metadata endpoint** builds each layer's advertised schema from `outputFields` + `geometry`.
2. The **authorizer** reads `requiredGroup`.
3. The **compute handler** reads `sourceTable`, `filterableFields`, `groupBy`, `maskRule`, `minPopulation`.

This guarantees a dataset can never drift into a state where the picker shows fields the query doesn't produce, or the auth gate guards a different group than the item is shared to.

**Where it lives (operational choice):** a JSON/YAML file bundled in the Lambda package (simplest; redeploy to change); or DynamoDB / AWS AppConfig / SSM Parameter Store (edit datasets without redeploy, with versioning); or a metadata table in RDS. The *shape* is identical regardless. Schema should be the **union** across all `computeType`s, with computation-specific fields optional, so multiple handler types don't fragment it.

### 5.6 Authentication and authorization flow

**Setup (one-time, per dataset):**
- Register the service URL as a Portal item via "Add item → from a URL". This creates a **referenced** item (a pointer + metadata), not a copy of data.
- **Do NOT enable "Store credentials with service item."** Storing credentials makes Portal proxy every request under a *single shared identity*, which destroys per-user group enforcement. Instead, the app attaches the signed-in user's token per request.
- Share the item to the dataset's group.
- Register the API Gateway domain as a **trusted server** in Portal (Organization → Settings → Security) and configure **CORS** on API Gateway, so the SDK will attach the user's Portal token cross-domain (preferably via the `X-Esri-Authorization: Bearer <token>` header, which keeps the token out of URLs and proxy logs).

**Discovery (per session):**
1. User signs in (OAuth) → app holds the Portal token and the user's group memberships.
2. App queries Portal for items shared to the user (content/search filtered to feature-service items). Portal returns only items shared to groups the user belongs to → the picker shows only entitled cards. Non-entitled datasets are simply absent.

**Query (per request):**
1. User selects the item; the app builds a `FeatureLayer` from the item URL with a request interceptor that attaches the Portal token.
2. The layer reads `?f=json` for schema, then sends `/query` with the filter and token.
3. The request hits the **Lambda authorizer first.** It calls Portal `…/sharing/rest/community/self?token=<token>` to validate the token and read the user's `groups`, then checks them against the `requiredGroup` from the registry (keyed by the route's dataset). Invalid token or non-member → **deny (403)**. Results are cached by token for a TTL.
4. On allow, the **compute Lambda** pulls its scoped DB credential from Secrets Manager and runs, in order: parse + whitelist filter → `WHERE` on raw rows → `GROUP BY` → `SUM` → apply `<5` mask → enforce `minPopulation` suppression → join one geometry per group → serialize a masked FeatureSet. Raw counts exist only in memory and are never serialized.

**Two independent gates, same group:**
- **Item sharing** controls *visibility* in the picker (convenience + first filter).
- **The authorizer** controls *access* to data (the real boundary), re-checked against live Portal membership on every call.
- A leaked URL is inert: without a valid token belonging to a current group member, the authorizer rejects before any data logic runs (satisfies S2).

### 5.7 Security summary (mapping to requirements)

- **S1 (no raw exposure):** raw data lives only in RDS, reachable only by compute Lambdas; raw counts computed in-memory and never serialized; table/schema/mask details kept off Portal.
- **S2 (group-enforced per request):** authorizer validates token + group against Portal on every `/query`; item sharing is a secondary visibility gate.
- **S3 (no injection):** `filterableFields` whitelist + parameterized queries; no `where` string concatenation.
- **S4 (differencing):** `minPopulation` / complementary suppression enforced in the compute Lambda after aggregation.
- Defense in depth: per-Lambda least-privilege DB grants mean a compromised handler cannot read other datasets' tables.

---

## 6. Open items / next steps for implementation

1. **Registry schema, finalized** — the union of fields across all `computeType`s, with computation-specific fields optional. This is the spine; design it first.
2. **Minimal metadata JSON** — exact `/FeatureServer` and `/FeatureServer/0` payloads that satisfy Portal registration and let the SDK build the layer cleanly.
3. **`/query` handler** — parameter parsing (`where`, `outFields`, `returnCountOnly`, `returnIdsOnly`, `resultOffset`, `resultRecordCount`, `outSR`), filter whitelisting → parameterized SQL, FeatureSet construction (incl. geometry).
4. **Pagination semantics** — `resultOffset`/`resultRecordCount`, `exceededTransferLimit`, `maxRecordCount`.
5. **Differencing-attack policy** — exact rule(s): minimum filtered-population threshold, complementary suppression, and/or query budgeting.
6. **Authorizer** — Portal `community/self` validation, group check against registry, caching strategy and TTL, `X-Esri-Authorization` header handling.
7. **Portal integration** — trusted-servers entry, CORS config, confirm the SDK attaches the token cross-domain; verify with the target ArcGIS Enterprise version.
8. **Data tier** — RDS Proxy setup, per-Lambda IAM/DB users and grants, Secrets Manager wiring.
9. **Compute-type catalog** — enumerate the distinct computation handlers actually needed (e.g. `count-mask-aggregate`, `geom-aggregate`) and map existing datasets onto them.

---

*End of specification.*
