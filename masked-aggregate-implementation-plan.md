# Privacy-Masked Aggregate Feature Services — Implementation Plan

**Companion to:** *Privacy-Masked Aggregate Feature Services — Architecture Specification (Rev 2)*
**Date:** 2026-07-01
**Purpose:** A phased, risk-first plan. It starts with the cheapest experiments that could *disprove* the approach, gets a thin end-to-end slice working, then incrementally adds abstractions (registry, separate auth service, safe SQL, hardening). Each phase states the hypothesis it proves, what to build, the exit criteria, what is deliberately deferred, and the risk it retires.

---

## How to read this plan (principles)

1. **Walking skeleton first.** Get one dataset working end-to-end — DB → custom endpoint → SDK on a map — before broadening to many datasets or adding config layers. A thin vertical slice that actually renders is worth more than any amount of horizontal scaffolding.
2. **Sequence by risk, not by architecture layer.** Do the cheapest thing that could kill the whole approach *first*. Build abstractions only after the thing they abstract is proven.
3. **Standing filter-safety rule.** Raw user-authored SQL must never hit real data via string concatenation. Until the parser exists (Phase 5), all filter proofs use either (a) a throwaway/seeded database where injection is harmless, or (b) structured/parameterized filters. Proving "filters run before aggregation" does **not** require unsafe SQL — a parameterized filter proves the ordering just as well.
4. **Each phase is releasable and reversible.** No phase depends on a later one to be correct.

---

## What we are actually de-risking (riskiest assumptions, ranked)

The explicit ask — "prove I can run user queries before aggregation/masking" — is important, but note that the filter→aggregate→mask *ordering* is trivially true in SQL and is the **lowest** technical risk. The assumptions that could actually sink the approach are the ArcGIS integration ones. The plan front-loads those.

| # | Assumption | Risk | Cheap to test? | Retired in |
|---|---|---|---|---|
| A1 | The ArcGIS JS SDK will consume a **hand-rolled** Feature Service (our own JSON) as a normal `FeatureLayer` — render it, show its attribute table, send filters to it. | **HIGH** — if false, Approach A is dead | Yes (local server + scratch app) | **Phase 1** |
| A2 | The SDK will **attach the user's Portal token** to our custom cross-domain endpoint (trusted-servers / `X-Esri-Authorization`), so the authorizer can enforce group membership — rather than falling into a username/password prompt. Version-dependent. | **HIGH** | Medium (needs real Enterprise) | **Phase 3** (spike earlier) |
| A3 | Portal's `addItem` **accepts** a custom endpoint URL as a Feature Service item and the app discovers it via Portal search. | **MEDIUM** | Yes | **Phase 2** |
| A4 | Filters can run **before** aggregation/masking, per request, dynamically (the explicit ask). | **LOW** (it's just SQL) | Yes (no infra) | **Phase 0** |
| A5 | One parameterized handler + a registry can serve **multiple** datasets with config-only onboarding. | **LOW** | Yes | **Phase 4** |

> **Recommendation:** run a small **auth spike (A2)** in parallel with Phases 0–2, because it is the one HIGH risk that needs the real Enterprise environment and can have the longest lead time (trusted-server config, cert/HTTPS, SDK token behavior on your specific version). Don't let it surprise you at Phase 3.

---

## Phase 0 — Prove the pipeline (local, no ArcGIS)

**Hypothesis (A4):** a user filter applied to raw rows, then `GROUP BY`, then mask, produces correct per-request masked counts, and raw counts never appear in the output.

**Build**
- Local Postgres (with PostGIS) or even SQLite. Seed one table: `postal_code, level, gender, event_date, shape` (or lat/lon), with several postal codes, some deliberately below the mask threshold.
- One query, parameterized filter:
  `SELECT postal_code, CASE WHEN COUNT(*) < :t THEN '<5' ELSE COUNT(*)::text END AS count_display, <one representative geometry> FROM t WHERE <filter> GROUP BY postal_code`.
- A tiny test script that runs it with filter A and filter B.

**Exit criteria (done when)**
- Filter A and filter B return **different** masked counts for the same postal codes (proves filter-before-aggregate).
- Cells below threshold render as `"<5"`; the raw integer never appears in the output rows.
- One geometry returned per postal code.

**Deferred:** everything ArcGIS. **Filters here are parameterized/structured** (safety rule).

**Risk retired:** A4 — the core data claim the user wants to see. (Fast: hours, not days.)

---

## Phase 1 — Walking skeleton: one custom Feature Service, consumed by the SDK

**Hypothesis (A1):** the SDK will treat our hand-rolled service as a real feature layer. **This is the make-or-break phase.**

**Build**
- A minimal HTTP service — start **local** (FastAPI/Express) for a fast loop, then lift to **Lambda + API Gateway** once green — exposing three endpoints, hardcoded for one dataset:
  - `GET /FeatureServer?f=json` → service-root JSON (`currentVersion`, `layers` array).
  - `GET /FeatureServer/0?f=json` → layer metadata: `fields` (incl. `objectIdField`), `geometryType: "esriGeometryPoint"`, `spatialReference`, `capabilities: "Query"`, `maxRecordCount`, `extent`.
  - `GET|POST /FeatureServer/0/query` → parse `where`, run the Phase 0 pipeline, return a FeatureSet `{ objectIdFieldName, geometryType, spatialReference, fields, features: [{ attributes, geometry }] }`. Geometry hand-built as `{ x, y, spatialReference }`.
- A scratch JS SDK app: `new FeatureLayer({ url })`, add to a `MapView`/`SceneView`; open the attribute table; apply a `definitionExpression` (or a filter widget) and observe.

**Exit criteria (done when)**
- The layer **renders** on the map purely from its URL.
- The **attribute table** shows `postal_code` + `count_display`.
- A filter set in the app **changes the displayed counts**, and `"<5"` appears where expected.
- No raw count is present in any response, attribute, or network payload.

**Deferred:** auth (open endpoint), registry (hardcoded), Portal (added by direct URL, not yet an item), safe parser (controlled filters only).

**Verify (open items from the spec):** the *minimal* service/layer JSON the SDK actually requires; `f=json` vs `f=pjson`; **CORS** (the browser calls your domain cross-origin). Expect to iterate on the metadata JSON until the SDK stops complaining — budget for this.

**Risk retired:** A1 — the viability of the entire approach. If the SDK refuses the hand-rolled service here, stop and reconsider before investing further.

---

## Phase 2 — Portal registration & discovery

**Hypothesis (A3):** Portal accepts the custom endpoint as a Feature Service item and the app discovers it through Portal.

**Build**
- Ensure the Phase 1 endpoint is on **API Gateway + Lambda** with a stable HTTPS URL, valid cert, and CORS.
- Register it as a Portal item — **manually first** (Add Item → URL → type *Feature Service*), then **script** it via the ArcGIS API for Python (`gis.content.add(...)` then `item.share(...)`). Do **not** store credentials; do **not** pass `serviceProxyParams`.
- Share to a test group. Point the app's real **Portal-driven picker** at it.

**Exit criteria (done when)**
- The item appears in the app's picker via Portal search (not a hardcoded URL).
- Selecting it → query → render works exactly as Phase 1.
- The scripted `addItem` + `share` is idempotent and re-runnable.

**Verify:** Portal `addItem` accepts the custom endpoint (it may probe `?f=json`); HTTPS/cert is trusted; item type resolves to *Feature Service*.

**Risk retired:** A3 — discovery / U1.

---

## Phase 3 — Authentication (authorizer delegating to Portal)

**Hypothesis (A2):** the SDK attaches the Portal token to our endpoint, and an authorizer can enforce group membership per request. **The second HIGH risk — isolate it.**

**Build**
- A **Lambda authorizer** on API Gateway (separate from compute), validating the token against Portal `…/sharing/rest/community/self?token=…` and checking the required group. (Optionally spike the check inline first, then extract to the authorizer as the proper form.)
- App-side: attach the token via a request interceptor (`X-Esri-Authorization: Bearer <token>`, or `customParameters`). Register the API Gateway domain as a **trusted server** in Portal; configure CORS to allow the auth header.
- Keep **metadata endpoints open**, gate only `/query`.

**Exit criteria (done when)**
- Group **member** → `/query` returns data. **Non-member** → 403. **Expired/invalid/no token** → 403.
- A leaked URL is inert without a valid member token.
- Removing a user from the group blocks them on the next request (after cache TTL).

**Verify (version-dependent, the crux of A2):** the SDK actually sends the Portal token cross-domain to the trusted-server domain and does **not** drop into a username/password prompt, on *your* Enterprise version. This is why the parallel spike matters.

**Risk retired:** A2, S2.

---

## Phase 4 — Registry + second dataset (prove config-only onboarding)

**Hypothesis (A5):** one parameterized handler + a registry serves many datasets; adding one is config-only.

**Build**
- Extract the hardcoded config into the **minimal registry** (`defaults` + `services`, with per-layer `requiredGroup`/`sourceTable`/`groupBy`).
- Parameterize the compute handler and the metadata builder to read the registry keyed by the **route path segment**; the authorizer reads `requiredGroup` from the same registry.
- Implement `deriveFields()` (schema introspection + module-level cache), using the **stable-schema / no-pivot** approach (breakdowns via filter).
- **Add a second dataset** as config-only: a registry entry + a Portal item, **no new code**.

**Exit criteria (done when)**
- Two datasets are served by one handler; onboarding the second required only a registry entry + `addItem`/share.
- Metadata and `/query` derive fields from the **same** function keyed on the full (unfiltered) table (no per-query schema drift).

**Risk retired:** A5, O1/O2.

---

## Phase 5 — Safe filter parser (unlock raw user SQL on real data)

**Hypothesis:** raw user-authored SQL can be accepted safely.

**Build**
- Introduce **`sqlglot`** (Python) parse → validate → re-emit: walk the AST, accept only a boolean predicate over columns in the **derived allow-set minus `filterColumnDenylist`**, reject subqueries/functions/`UNION`/comments/multi-statement, and re-emit literals **parameterized**. Decide the `OR`/nesting policy.
- **Only now** point raw user SQL at production data (before this, structured filters / throwaway data).
- Add `minGroupTotal` + complementary suppression (S4, single-query).

**Exit criteria (done when)**
- An **injection corpus** (`UNION SELECT …`, `--`, `;`, subselect, disallowed column, stacked statements) is rejected in full.
- Valid filters pass and produce correct masked output.
- Groups below `minGroupTotal` are suppressed.

**Decision checkpoint:** if the app's "custom SQL" turns out to be a filter UI in disguise, switching to **structured filter JSON** deletes this entire component. Confirm the requirement before building the parser — it's the single most security-sensitive piece.

**Risk retired:** S3, S4 (single-query).

---

## Phase 6 — Production hardening

**Build (roughly in priority order)**
- **Data tier:** RDS Proxy; per-Lambda least-privilege DB users/grants (each handler reads only its table); Secrets Manager.
- **REST completeness:** pagination (`resultOffset`/`resultRecordCount`, `exceededTransferLimit`, `maxRecordCount`), `returnCountOnly`, `returnIdsOnly`, `outSR`.
- **Schema cache:** refresh strategy / cache-bust endpoint; add the domain-lookup table **only if** a specific pivot column is unindexed-and-large.
- **Statistical:** cross-query differencing budgeting (open research — not covered by `minGroupTotal`).
- **Observability:** structured logs and metrics, alarms — and a hard rule that **raw counts and tokens are never logged**.
- **Delivery:** IaC (CDK/SAM/Terraform), CI/CD, staging vs prod, authorizer result caching, load/perf test under concurrency.
- **Sign-off:** security review of the authorizer and the filter parser.

**Exit criteria:** meets all spec requirements (S1–S4, F1–F4, U1–U3, O1–O2) under production load with monitoring and a passed security review.

---

## Cross-cutting tracks (run throughout)

- **Testing:** unit tests for the pipeline (Phase 0 onward); **contract tests** asserting the service/layer/query JSON matches what the SDK expects (Phase 1 onward); integration tests driving the SDK; the injection corpus (Phase 5).
- **Never-log list:** raw counts, tokens, full `where` strings with bound values.
- **Filter-safety gate:** no raw SQL to real data before Phase 5.
- **Auth spike (A2):** start in parallel with Phase 0–2; it has the longest environmental lead time.

---

## Suggested shape (dependencies, not fixed durations)

```
Phase 0 ──► Phase 1 ──► Phase 2 ──► Phase 4 ──► Phase 5 ──► Phase 6
                         │
Auth spike (A2) ─────────┴──► Phase 3 ──────────────────────┘
(runs in parallel from the start)
```

Phases 0–1 are the proof-of-concept the request centers on. Phase 1 is the go/no-go gate for the whole approach. Phase 3 can slot in after Phase 2 (or earlier if the spike is green). Phases 4–6 are incremental abstraction and hardening.

---

## Decision points to resolve as you go

1. **Raw SQL vs structured filters.** The biggest lever. If structured filters suffice, Phase 5 shrinks to almost nothing and the app's contract gets much safer — and it even reopens whether Approach B (spec §3.2) is preferable. Confirm with the app owner **before Phase 5**, ideally before Phase 1.
2. **Pivot vs filter-driven breakdowns.** Default to filter-driven (stable schema). Only adopt pivots if simultaneous cross-tab display without filtering is a hard requirement.
3. **Registry storage.** Bundled file (simplest) vs DynamoDB/AppConfig/SSM (edit without redeploy). Start with a file; migrate if editing cadence demands it.
4. **Local-first vs Lambda-first for Phase 1.** Local server iterates faster for the SDK-JSON fight; Lambda is the real target. Recommend local until the SDK is happy, then lift.
5. **IaC tool** (CDK/SAM/Terraform) — pick before Phase 6, ideally stub from Phase 2.

---

*End of implementation plan.*
