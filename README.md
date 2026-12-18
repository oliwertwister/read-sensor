# read-sensor

Public weather/telemetry dashboard designed to operate within free service tiers, subject to provider limits and terms. It combines local sensor data, observations, satellite imagery and ICON-EU model products.

- **Live:** https://oliwertwister.github.io/read-sensor/
- **Source:** https://github.com/oliwertwister/read-sensor

## Documentation

- **Setup, credentials, running and verification:** [`docs/RUNBOOK.md`](docs/RUNBOOK.md)
- **Cross-platform development/testing:** [`docs/CROSS_PLATFORM.md`](docs/CROSS_PLATFORM.md)
- **Satellite pipeline:** [`satellite/README.md`](satellite/README.md)
- **ICON-EU / R2 model pipeline:** [`model/README.md`](model/README.md)
- **Production workflow:** [`.github/workflows/pages.yml`](.github/workflows/pages.yml)
- **Third-party notices:** [`vendor/THIRD_PARTY_NOTICES.md`](vendor/THIRD_PARTY_NOTICES.md)
- **Offline toy dashboard:** [`docs/RUNBOOK.md`](docs/RUNBOOK.md#offline-local-dashboard)

Keep operational instructions in the runbook and component internals in their component README; this file is only the project overview.

## Architecture

```text
Sensor computer ──encrypted reading──> Request service ──valid reading──> Sensor history database
 (CPU temperature, every 5 min)             ^                                (30 days max)
                                            │ browser requests sensor data
                                            │
Request service ──every 15 min: delete expired readings and start build──> Build job
Weather and satellite sources ──> Build job <── code change or manual start
                                      │
                                      ├─ publishes files ──> Public website ──> Browser
                                      │
                                      └─ uploads model files through the
                                         identity-checking request service
                                                        │
                                                        v
                                               Restricted file storage

Browser ──archive request──> Request service ──reads selected bytes──> File storage
Browser <──requested bytes── Request service <──selected bytes─────── File storage
```

The sensor computer starts each connection; it does not accept inbound connections. The
model files are not directly public in storage: the request service lists runs and returns
requested parts of a file to the browser. The browser does not need a separate sign-in.

## What the dashboard contains

- **Sensors** — D1-backed telemetry, charting, averaging and CSV export.
- **Weather / aviation / SYNOP** — public forecasts, aviation reports and SYNOP (standard coded reports of surface weather observations from weather stations).
- **Satellite** — EUMETView Geo Colour fallback plus native MTG/FCI Satpy products; four recent complete snapshots are retained on Pages.
- **ICON-EU** — current rendered raster/vector/query products on Pages plus immutable numerical Zarr runs in private R2.
- **Model archive** — recent R2 runs are indexed by the Worker; historical numerical reads are decoded in a same-origin Web Worker without weakening the main page CSP.
- **Berlin map / local geometry** — Leaflet/OpenStreetMap with browser-side local geometry loading.

## Storage model

The public website host stores the current browser-ready products: WebP images, GeoJSON,
JSON and compact numerical grids. It does **not** store the full model archive.

Restricted file storage keeps immutable ICON-EU model runs under
`icon-eu/runs/<UTC run>/`. The browser requests historical values through the request
service, which can return only the needed byte ranges. Selecting an existing run does not
create another copy.

A small SQL database keeps bounded sensor history. Original satellite and model input
files are temporary build inputs and are not retained.

## Guardrails

| Resource | Policy |
| --- | --- |
| D1 telemetry | maximum 30 days |
| Model archive expiry | 14-day storage lifecycle rule; must be enabled on the storage bucket |
| R2 cube | maximum 120 MiB and 2,000 objects per run |
| ICON publication | standard 00/06/12/18 UTC runs only; duplicates skipped |
| GitHub Pages | deployment fails above 500 MiB |
| Zarr on Pages | prohibited by the workflow |

The design principle is: **subset early, keep one canonical numerical copy, publish only the browser products that are actually needed.**

## Licensing

Upstream datasets retain their own licensing and redistribution conditions. Native EUMETSAT FCI ingestion is credential-gated; the public site publishes derived products rather than original licensed Level-1c files. See the component READMEs for source-specific details.
