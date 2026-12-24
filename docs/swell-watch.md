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
