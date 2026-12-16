# ZigOS Cost Mgmt Monitoring

Register subscriptions, review renewals, flag incomplete records and compare active commitments. Cloud spend shows the Azure month-end forecast with its supporting inputs.

The shared staging release uses ZigOS login and tenant-wide Azure collection. Follow the [Azure staging runbook](deploy/README.md) for deployment settings, provider grants, data transfer, and live acceptance. In the app, open **Integrations** to check source coverage, **Forecasts** for risk evidence and runway, and **Spend → Allocation** to export scoped totals.

## Run the live workspace

Configure the approved data sources, ZigOS callback, and session key using the [staging runbook](deploy/README.md). For local operation, save the live settings in the ignored `.env.live` file and run the following commands from the repository root.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
npm --prefix frontend ci
npm --prefix frontend run build
$env:ZIG_ENV_FILE = '.env.live'
python -m alembic upgrade head
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8002 --no-access-log
```

Open the HTTPS workspace origin registered in ZigOS. For local operation, forward that origin to the loopback server on port 8002 using your HTTPS reverse proxy.

For temporary access to live data on this computer, set `ZIG_LOCAL_ACCESS=1` in the server process and run Uvicorn with `--host 127.0.0.1 --port 8002 --no-proxy-headers`. Open `http://localhost:8002` directly. Restart without `ZIG_LOCAL_ACCESS` to require sign-in again. Hosted deployments always require ZigOS sign-in.

The [team module handoff](docs/zigos-cost-management-design.html#team-modules) assigns the four work areas, their source files and the checks needed before integration.

Use the [Predictive Cost Intelligence build plan](docs/zigos-predictive-ai-build-plan.html) for the next release architecture, team interfaces, user flow and production judging evidence.

## Microsoft 365, renewal charts, and Ask

Use **Spend → Microsoft 365** for plans synced from Microsoft Graph. The existing daily job refreshes plans and the owner directory. Integration managers can also sync on demand. Grant the source identity the Graph application permissions `Organization.Read.All`, `LicenseAssignment.Read.All`, and `User.Read.All` with admin consent for plans, lifecycle dates, and seat assignments. Finance and assigned owners can open seat holder details. Graph provides quantities and lifecycle dates. Microsoft list prices are labeled estimates until Finance enters the actual price.

Use **Renewals** to compare the next 12 months of scheduled bills by currency and review unused seats. Subscription billing dates generate recurring records for planning. Overview's reported-spend charts use the provider reporting sources. **Ask** streams answers over workspace spend and renewals when the existing `AZURE_OPENAI_*` settings are configured. Renewal advice uses those settings when available and labels its rule-based fallback.

The optional renewal summary channel uses `ZIG_RENEWALS_TEAMS_WEBHOOK_URL` and `ZIG_RENEWALS_TEAMS_DESTINATION`. Individual renewal messages continue to use the verified Teams workflow.

## Set up integrations

Open **Integrations → Add integration** and select a provider. Integration administrators can save credentials and sync each source individually. Microsoft 365 can use its existing Entra settings. Azure DevOps and Teams use the workspace Entra service principal. The Teams form sends a test to the Finance recipient on request. Enable reminders after the workflow confirms delivery.

Saved connection settings are encrypted and available to the API and worker. Hosted deployments use `ZIG_INTEGRATIONS_KEY` when set and otherwise derive an encryption key from `ZIG_SESSION_KEY`. Keep the configured key available when moving the database or rotating session keys. Local-only workspaces without these keys generate an ignored `.integration-key` in their data directory.

## Prepare Azure costs and evaluate forecasts

The batch job takes the categorized Azure cost CSV and its matching coverage CSV. It validates the source, aggregates observed historical charges by subscription, resource group, currency and day, and saves the model table to `data/forecasting/daily_costs_model.csv`. Provisional charges and unobserved days are excluded. The source files and the live dashboard database are read separately.

To run Chronos-2 on this workspace, use its forecasting environment and the two local exports:

```powershell
python -m venv --system-site-packages .venv-forecast
.\.venv-forecast\Scripts\python.exe -m pip install -r requirements-forecast.txt
.\.venv-forecast\Scripts\python.exe -m forecasting --costs data/azure_cost_training_2024-12-10_to_2026-12-09.csv --coverage data/azure_cost_training_2024-12-10_to_2026-12-09_coverage.csv --max-scopes 0
```

The first Chronos run downloads a pinned public model revision. Subsequent runs can use `--offline` with a populated cache. Inference uses the local CPU and local CSV data. Use `--prepare-only` to build the dataset or `--baselines-only` to score the baselines with standard Python. The default selects up to four eligible scopes. Use `--max-scopes 0` for every scope that has complete observations in the test windows.

The comparison uses three nonoverlapping 30-day test windows and scores both the first 7 days and all 30 days. Earlier windows select the method per scope and horizon. The newest window measures its accuracy. It compares Chronos-2, the same weekday and the 28-day mean. Outputs include `backtest_metrics.csv`, `model_selection.csv`, `backtest_predictions.csv`, `scope_coverage.csv` and a manifest with the data and model versions. Daily p10–p90 interval coverage and whole-horizon point error are reported separately. The 15% WAPE gate is a guide target for 30-day forecasts.

## Turn forecasts into budget warnings

Generate a warning snapshot after refreshing the local Azure budget cache, exporting recent costs and running the backtest above against that export.

```powershell
$env:ZIG_DATA_MODE = 'live'
$env:DATABASE_URL = 'sqlite:///file:zig_live.db?mode=ro&uri=true'
.\.venv-forecast\Scripts\python.exe -m forecasting.budget_warnings --costs data/azure_cost_training_2024-12-10_to_2026-12-09.csv --coverage data/azure_cost_training_2024-12-10_to_2026-12-09_coverage.csv
```

Open **Cloud spend** in the local live dashboard. Forecast-based budget warnings show actual Azure budgets matched to forecasts that passed the held-out accuracy check. Each projection adds reported spend to expected costs through month end. The view flags a likely budget crossing and a projection at 95% or more of the budget, and labels provisional charges. It includes the latest cost date, test error and highest-spend service for the month. Refresh the snapshot after each new export. The API hides expired projections based on the age of the snapshot, costs and budgets.

## Estimate a deployment before the first bill

In **Cloud spend**, use **Estimate a new Azure deployment**. Choose an Azure region or **Global services**, and search by service, product, SKU or meter name. Add the meters your deployment will use, then enter expected usage in each meter’s billing unit for the first 30 days. Add separate lines for charges such as storage capacity, operations and compute. Tiered prices appear as separate options. Enter the usage you expect to bill against each selected tier.

Live mode retrieves USD pay-as-you-go rates from the [Azure Retail Prices API](https://learn.microsoft.com/rest/api/cost-management/retail-prices/azure-retail-prices). ZigOS computes the first 30 days and the added spend through month end. It spreads usage evenly over time unless you supply a month-end quantity. Select a current resource group budget and confirm the deployment adds to it to check the combined projection. Taxes, contract discounts and charges outside the selected meters are excluded. For AI billing notes, set `OPENAI_API_KEY` and a Responses API model with remote MCP and structured output in `ZIG_PRICING_LLM_MODEL`. The notes search the [Microsoft Learn MCP server](https://learn.microsoft.com/en-us/training/support/mcp-developer-reference) using the public Azure service names. ZigOS calculates estimates and budget flags locally.

This workflow starts from a user-entered deployment. To measure an accuracy gain, record deployment dates, size, region and expected usage alongside actual billing and replay the same early forecast dates for Chronos-2 alone and the combined forecast. Compare first-week and first-30-day error, budget-warning lead time and false alerts. Keep deployment inputs and prices limited to what was known on each replay date.

## Scan resource groups across The Zig’s Azure tenant

Open **Predictive Analytics**, choose the next 7 or 30 days and select **Scan now**. Live scans use the configured Microsoft Entra service principal and discover enabled subscriptions it can read in `ZIG_AZURE_TENANT_ID`. The scan lists Azure resource groups, forecasts spend when enough billing history is available and flags projected month-end budget risks. The date and source are shown for each cost series. If Azure billing is unavailable, the scan can use a matching saved export with recent observations.

Set `MSAI_AZURE_TENANT_ID`, `MSAI_AZURE_CLIENT_ID` and `MSAI_AZURE_CLIENT_SECRET` in ignored `.env.live` and start the live server with `ZIG_ENV_FILE=.env.live`. The service principal authenticates Azure Resource Graph, subscription discovery, cost, budget, Azure Monitor and deployment catalog reads. Azure grants access through the principal’s roles in the relevant scopes. The same credentials are used for manual and automatic scans.

Automatic scans start on their own: immediately, then again after 6, 12 and 18 hours. When that 24-hour window ends, the next one starts without a button. The local server must be running when the scans are due. It stores the last completed results and the schedule in the workspace’s local scan database.

Use the forecasting Python environment for the live server to enable its cached Chronos-2 model. Scopes with enough history are evaluated against recent costs to choose between Chronos-2 and the simple baselines. When the scan can read Azure budgets, it uses the resource group’s whole-group monthly budget or the $500 USD workspace default for unbudgeted USD groups.

## Forecast Accuracy

Open **Forecasts → Forecast Accuracy** to compare Chronos-2 with the 28-day mean on three nonoverlapping 30-day windows. The first two windows select a model by 30-day total WAPE and the latest window tests both. The report uses the historical Azure export and the local Actual Cost cache. It excludes the open billing month and requires 90 contiguous input days per window. It reports coverage, keeps currencies separate, and includes unallocated costs in subscription totals. This retrospective comparison uses the billing data currently available. Posting delays and adjustments can change live results.

Use the backfill command to fill missing dates in closed months across the subscriptions visible to the service account. For the first operational run, request eight months to capture enough training and evaluation days. The optional 24-month run collects resource-group totals on earlier dates, retaining any resource-level rows the cache already holds. Backfill resumes from each subscription's successful dates. Successful empty responses, rejected requests, and access or rate-limit failures are reported separately. The historical CSV and coverage report are saved under `data/forecasting/azure_actual_costs_history.csv` and `data/forecasting/azure_billing_backfill.json`.

Refresh the report after billing history advances. This reads local data and runs the cached model on the CPU. Set `--allow-model-download` if the pinned model is missing locally.

```powershell
$env:ZIG_ENV_FILE = '.env.live'
$env:ZIG_DATA_MODE = 'live'
.\.venv-forecast\Scripts\python.exe -m forecasting.azure_backfill --months 8
.\.venv-forecast\Scripts\python.exe -m forecasting.azure_backfill --months 24 --group-totals
.\.venv-forecast\Scripts\python.exe -m forecasting.accuracy
```

The budget replay applies the last scan's budget limits to completed months and checks the two models weekly. It counts overruns predicted at least seven days before the actual threshold crossing, late and missed warnings, and false alerts. Historical budget changes are outside this replay. The **New and changed deployments** watchlist separately evaluates early estimates against their settled billing windows.

**Budget warning review** saves the first projected overrun for each group, currency and calendar month. Reviewers can mark the warning reviewed or reopen it. Once the month closes and complete billing is available, the queue shows actual spend, whether the original limit was reached, and lead time. Invoice-verified costs take precedence. Azure-reported costs are used from seven days after month end and can still change. Review activity and forecasts stay in ZigOS.

## Validate early deployment forecasts

Open **Forecasts → Azure forecasts → Deployments** to review Azure resources whose saved 30-day cost estimate exceeds $50 USD. Each manual or automatic scan considers previously unestimated resources. The first saved estimate is reused for the same Azure resource ID, including when additional change events appear. The watchlist keeps the billing or pricing evidence for the saved estimate.

The scanner projects a 30-day cost from recent Azure-reported USD charges when at least seven consecutive days are available. For standard Blob Storage and supported Container Apps Consumption deployments, it can also calculate costs from Azure configuration, observed usage and retail rates. Automatic scans use those inputs directly and consume no language-model tokens. Resources without enough billing evidence or supported rates stay pending.

The live scan and the existing daily job refresh Azure-reported Actual Cost for every enabled subscription visible to the service principal. The first run loads up to 120 complete UTC days. Daily refreshes revisit recent days to capture billing adjustments and preserve earlier costs if a request fails. **Azure billing sync** shows the result and data cutoff for each subscription. `data/forecasting/azure_actual_costs.csv` contains the local snapshot by subscription, resource group, resource and currency. Azure-reported charges can still change. To run a read-only billing refresh without generating reports or sending Teams messages, use `python -m forecasting.azure_billing` with `ZIG_ENV_FILE=.env.live`.

The watchlist displays reported charges as they arrive. For accuracy scoring, set `ZIG_AZURE_ACTUAL_COST_CSV` to a complete Azure Actual Cost CSV containing the forecast period. Specify the last invoice-verified date in `ZIG_AZURE_SETTLED_THROUGH` using `YYYY-MM-DD`. The scanner scores a deployment when 30 settled resource-level days are available in the export. It also shows paired forecast error for nonoverlapping 30-day resource-group windows and reports warning lead time and false alerts when the full budget month is available. Use the exported `ResourceId` column to reconcile a deployment’s charges independently of other costs in its resource group.

For PostgreSQL, start `docker compose up -d db` and set `DATABASE_URL=postgresql+psycopg://zig:localdev@127.0.0.1:55432/zig_finops` in `.env` before running migrations. The example password is only for local development.

## API

| Route | Purpose |
| --- | --- |
| `GET /health`, `GET /ready` | Service and database health |
| `GET /meta` | Available providers, currencies, latest cost date |
| `GET /costs/summary` | Month-to-date cost and provider breakdown |
| `GET /forecasts` | Month-end estimate, empirical range, baseline version and rolling backtest metrics; optional `provider` and `currency` filters |
| `GET /intelligence/budget-warnings` | Latest forecast-based Azure resource group budget warnings in live mode |
| `POST /intelligence/deployment-estimates` | Estimate added Linux VM compute and compare it to an eligible budget forecast |
| `GET /intelligence/deployment-meters`, `POST /intelligence/deployment-meter-estimates` | Find Azure retail meters and estimate a deployment’s combined cost and budget impact |
| `GET /intelligence/tenant-scans`, `POST /intelligence/tenant-scans` | Read the last scan and start a 7-day or 30-day forecast scan |
| `POST /intelligence/tenant-scans/deployments/{id}/estimate` | Save a deployment’s original estimate for settled-billing comparison |
| `POST /intelligence/tenant-scans/deployments/{id}/auto-estimate` | Read a detected resource and save its automatic 30-day charge estimate |
| `PUT /intelligence/tenant-scans/schedule`, `DELETE /intelligence/tenant-scans/schedule` | Start or stop the 24-hour scan schedule |
| `GET /resources` | Inventory with owner, utilization, and 28-day spend |
| `GET /recommendations` | Low-utilization opportunities needing review |
| `GET /anomalies` | Robust daily spending spikes |
| `GET /alerts` | Budget and renewal signals |
| `GET /subscriptions`, `POST /subscriptions`, `PUT /subscriptions/{id}` | Register, normalize and review recurring subscriptions |
| `POST /subscriptions/{id}/decision`, `GET /subscriptions/{id}/history` | Record a renewal decision and inspect audit history |
| `GET /renewals/inbox`, `POST /renewals/check` | Read scheduled in-app reminders and check for due records |
| `POST /budgets` | Set a monthly budget |
| `GET /imports`, `POST /imports` | Import history and idempotent charge import |

`POST /imports` accepts JSON containing a source and charge records. Example:

```json
{
  "source": "approved-invoice-csv",
  "records": [{
    "provider": "Azure",
    "source_key": "invoice-123-line-1",
    "usage_date": "2026-12-01",
    "amount": "12.45",
    "currency": "USD",
    "charge_type": "usage",
    "resource_external_id": "vm-01"
  }]
}
```

The unique identity is `(provider, source_key)`; importing the same record again does not double costs. When a record with the same key changes, its amount and other mapped fields are updated. Values retain their billing currency. Credits and refunds should be supplied with their signed amounts. Unknown owners stay unknown.

## Import authorized costs

### Live workspace

**Overview** shows month-to-date charges for the connected Azure subscriptions and any imported billing sources. It uses Azure Cost Management for successfully queried Azure dates and the local imports for gaps, keeping currencies separate. The vendor, currency and Azure subscription filters use the observed costs and registered tools in the workspace.

**Subscriptions** shows connected Azure billing accounts and the Microsoft licences visible to the service account. Microsoft Graph provides [licence plans and seat counts](https://learn.microsoft.com/en-us/graph/api/subscribedsku-list?view=graph-rest-1.0). Enter your own prices, owners and renewal dates when adding a plan to the register. The add form also supports Azure DevOps, OpenAI API, Claude and custom tools. Set `ZIG_ALLOW_LIVE_SUBSCRIPTION_WRITES=1` in the local `.env.live` to enable registry and renewal edits. This flag covers subscription operations only.

The manual import CLI uses the subscription configured in `.env.live` as its reference and authenticates through the live service principal. Predictive Analytics discovers subscriptions at tenant scope. Run these commands from the repository root:

```powershell
$env:ZIG_ENV_FILE = '.env.live'
$azureSubscription = Read-Host 'Azure subscription ID configured in .env.live'
python -m alembic upgrade head
python -m backend.import_cli azure --subscription $azureSubscription --start 2026-11-01 --end 2026-12-04 --dry-run
python -m backend.import_cli azure --subscription $azureSubscription --start 2026-11-01 --end 2026-12-04
python -m uvicorn backend.main:app --host 127.0.0.1
```

The live profile also reads VM `Percentage CPU` daily averages from [Azure Monitor metrics](https://learn.microsoft.com/en-us/rest/api/monitor/metrics/list?view=rest-monitor-2023-10-01). Backfill with `python -m backend.import_cli azure-metrics --subscription $azureSubscription --start 2026-09-04 --end 2026-12-03`. The end date is exclusive. The daily task refreshes the last seven complete days. A failed Azure Monitor read is logged and cost reporting continues. Low CPU creates a utilization review item.

The Azure connector reads daily [Cost Management Query](https://learn.microsoft.com/en-us/rest/api/cost-management/query/usage?view=rest-cost-management-2026-06-01) pre-tax usage and [Resource Graph](https://learn.microsoft.com/en-us/rest/api/azureresourcegraph/resourcegraph/resources/resources?view=rest-azureresourcegraph-resourcegraph-2024-04-01) inventory. These figures are not reconciled invoice totals. The signed-in identity needs Cost Management query access and resource inventory read access on that subscription. Do not import an Azure invoice CSV alongside the same Cost Management period until duplicate charges have been reconciled.

The live API disables its write routes by default; use the local import commands. The dashboard labels live mode, shows an empty state before the first import, and keeps billing currencies separate.

On December 3, 2026, the MCPP import loaded 4,666 USD daily cost rows dated November 1–December 3 and 331 inventory entries. The live database contains no synthetic charges. Repeating the same import range updates existing rows by stable source key.

### CSV invoices and OpenAI

A CSV can use `source_key,date,provider,resource_id,cost,currency,charge_type,invoice_id,subscription_external_id`. The guide's `date,provider,resource_id,metric,quantity,unit,cost,currency` layout is also accepted. Provide a stable `source_key` or `billing_record_id` for real exports so later billing corrections update the right row. If none is present, the importer uses a content hash: repeated identical files are safe, but a corrected row will be treated as a new charge. In live mode, Azure rows must identify the allowed Azure subscription. Use a distinct `--source` for each invoice source.

```powershell
python -m backend.import_cli csv C:\path\to\costs.csv --source approved-export
python -m backend.import_cli csv C:\path\to\azure-export.csv --source azure-export --azure-export
```

The Azure CSV mode recognizes common Cost Management columns including `Date`, `ResourceId`, `SubscriptionId`, `CostInBillingCurrency`, `BillingCurrencyCode`, `ChargeType`, and `InvoiceId`. Check the mapped totals against the export before using them for decisions.

With an authorized OpenAI admin key in the environment, the connector can fetch organization cost buckets and save raw pages locally under ignored `data/raw/`:

```powershell
$env:ZIG_ENV_FILE = '.env.live'
$env:OPENAI_ADMIN_KEY = '<admin key>'
python -m backend.import_cli openai --start 2026-11-01 --end 2026-12-01
```

The key is read only by the server-side connector. The API route and connector are documented by [OpenAI](https://developers.openai.com/api/reference/resources/admin/subresources/organization/subresources/usage/methods/costs). No OpenAI admin key or invoice CSV is available in this workspace yet, so neither source has been imported.

## Verification

```powershell
python -m pytest -q
cd frontend
npm run build
```

## Predictive engine

Open **Cloud spend** in ZigOS for the Azure month-end estimate, observed costs, projected usage, known commitments, and daily backtest evidence. The forecast API returns training dates, backtest MAE and an empirical range when enough history exists.

The engine compares a trailing 28-day mean with the same-weekday baseline using chronological one-day backtests. The weekly forecast now repeats its weekday pattern over the full remaining month. The model is selected separately for each provider and currency; use `GET /forecasts?provider=Azure&currency=USD` for a provider-specific result. The live MCPP data currently has one provider and about a month of history. An estimate is available, but the month-end range is **not a calibrated probability interval**. Add longer verified history and reconcile costs with invoices before treating accuracy metrics as operational targets. Advanced forecasting models, model drift monitoring, and scheduled retraining remain future work. Credit runway estimates now require a verified balance and matching consumption data.

Cloud spend surfaces MCPP resource group budget risks. The [objective tracker](docs/goals.md) records the broader resource intelligence goals. Resource groups without a configured Azure budget use a $500 USD workspace fallback.

The live API also exposes `GET /forecasts/horizons`, `GET /costs/allocation?dimension=project`, `GET /budgets/resource-groups`, `GET /credits/runway`, and `GET /intelligence/readiness`. Longer-horizon forecasts return `available: false` until enough continuous history is present.

`GET /usage/forecast?resource_id=...&metric=...&unit=...` returns resource usage horizons when matching records exist. `GET /scenarios/client-onboarding?daily_variable=5&monthly_fixed=100&one_time=20&months=6` calculates an incremental cost from the supplied assumptions.

To record a verified credit balance or resource usage export locally:

```powershell
$env:ZIG_ENV_FILE = '.env.live'
python -m backend.import_cli credit --provider OpenAI --name 'API credits' --remaining 100 --unit USD --as-of 2026-12-03 --source 'verified-admin-balance'
python -m backend.import_cli usage-csv C:\path\to\usage.csv --source azure-monitor-export
```

Usage CSV columns are `provider,resource_id,date,metric,quantity,unit`. Resource IDs must already exist in the authorized inventory. Replace the illustrative credit amount with a verified balance before running that command.

The registered `ZigOS-MCPP-Intelligence` Windows task runs at 08:00 Africa/Lusaka when the signed-in Windows user session is available. It runs [run_daily.ps1](scripts/run_daily.ps1), re-fetches a seven-day MCPP window using the Azure service principal, and writes ignored JSON reports to `data/reports/` plus logs to `logs/`. It is allowed to run on battery power and starts when the machine becomes available. You can run `python -m backend.daily_job --no-sync` to rebuild reports without Azure requests. Teams delivery stays off until `TEAMS_DESTINATION_NAME`, `TEAMS_WEBHOOK_URL`, and `TEAMS_DELIVERY_VERIFIED=1` are set locally. Use `python -m backend.daily_job --no-sync --notify` to test the workflow, then check its run history and the destination chat before setting the verification flag. An HTTP 202 from the webhook confirms acceptance. Check the chat to confirm delivery. Authenticated Power Platform workflow URLs use a separate Power Automate identity. The current Teams sender requests that token through the signed-in Azure CLI account and uses the Teams webhook Adaptive Card schema. Once verified, `python -m backend.daily_job --no-sync --notify --retry-accepted` resubmits alerts accepted during a failed workflow test. The webhook can be created with a [Teams Workflows chat template](https://learn.microsoft.com/en-us/microsoftteams/platform/webhooks-and-connectors/how-to/add-incoming-webhook?tabs=newteams%2Cdotnet). Keep the URL in `.env.live`, which is ignored by Git.

## Verify a live release

- Forecast ranges reflect the empirical error on the available data. Use closed-period accuracy, warning lead time, and false-alert counts when checking forecasting targets.
- Source health is tracked separately for Azure, Microsoft 365, Azure DevOps, OpenAI, Claude, and Teams. Confirm each source in the staging environment with its authorized credentials and verify one Teams message in its intended destination. HTTP 202 records workflow acceptance.
- Load approved staging records and verified invoice evidence through the runbook. Every workspace requires ZigOS authentication.
