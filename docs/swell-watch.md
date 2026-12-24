# Swell watch

Replaces the single “Next swell / Best break” travel card in the shared
Community → Stays & Travel surface. Up to three forecast-backed picks show
the break, destination, best day, offshore swell/period, wind, a short reason
and a forecast link. Mobile stacks the cards; wide layouts show them side by side.
Across regions favours one qualifying pick per watch group before filling any
remaining slots. Bali, Australia and Elsewhere filters operate on the same
response in memory; they neither fetch again nor change entitlement.

The existing `/forecasts/next-swell` endpoint keeps its legacy primary fields
for installed older clients, adding a bounded `picks` array (maximum nine).
Ranking selects one best day per break with stable day/ID ties, not repeated
days from the same break. Eligibility thresholds and positive/negative cache
TTLs stay unchanged. Missing/failed/estimated forecasts never become filler.

The nine-spot scan now gives each group three candidates:

- Bali: Uluwatu Peak, Echo Beach, Medewi.
- Australia: Snapper Rocks, Bells Beach, Surfers Point (Margaret River).
- Elsewhere: Siargao, Jinzun Harbor, Main Point (Sri Lanka).

This is a sampled watchlist, explicitly not an exhaustive or personalised
worldwide ranking. Margaret River remains eligible, but cannot occupy all three
default cards. No arbitrary rotation, invented forecast, new provider, extra
per-refresh load above nine, higher concurrency, credential or plan change was
added. The provider calls remain at most five concurrent; current caches and
API rate limits remain in force. Detailed forecast access remains unchanged.

Tests cover pool size/group balance, distinct best days, stable ties, legacy
responses, model parsing bounds, default diversity, empty/failed regions,
phone/desktop and light/dark layouts, and forecast navigation. No live forecast
provider call or physical-phone result is implied by those fixture tests.

## Release — December 24, 2026

Source `18ca172eec0d00943b883f1b457da5edfb02408d` passed full branch CI
[51582996906](https://github.com/Tytansh/Tydes/actions/runs/51582996906) and main
CI [51583917417](https://github.com/Tytansh/Tydes/actions/runs/51583917417):
1,765 backend tests (3 skipped), 1,400 Flutter tests, analysis, recovery/workload
checks and unchanged web performance budgets. Fresh web output measured
4,596,868 initial JS bytes / 1,312,585 gzipped bytes.

After the backend restart, `/health/ready` returned ready and the live OpenAPI
confirmed the bounded `picks` response with maximum nine. This was a metadata
check, not a paid forecast fetch or real-weather ranking assessment.

Website version 169 published successfully to the existing public Site/custom
domain. Source `283083d2748f5af8b48e321d73eff45eb878b818`; saved version
`appgprj_6ad5dd5482d48191b7e963eb381e1818~appgver_b9322eeaacc881918bafdc393f442e51`;
deployment `appgdep_6b2d1009f3508191881fa3c5cd861306`.

The matching simulator build was installed without erasing app data. Signed
iPhone candidate 6 is preserved in the [distribution record](testflight-preparation.md),
not installed on the physical phone or uploaded to Apple. No signed-in browser
or physical-phone visual verification is claimed; responsive/widget tests cover
the shared view, filters, empty states and forecast navigation.
