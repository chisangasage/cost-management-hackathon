# ZigOS objective tracker

Status on 2026-12-03. These are implementation checkpoints, not claims that company-wide coverage or accuracy targets have been met. MCPP Subscription is the only authorized Azure scope in the live profile.

| Objective | Current capability | Evidence / next requirement |
| --- | --- | --- |
| Centralized resource management | Partial | 346 MCPP resources including historical cost-only IDs; 95.66% have discovered metadata. Other providers and subscription records are not connected. |
| Automated data collection | Partial | MCPP Cost Management, Resource Graph, and nine active Azure budgets can be refreshed daily. OpenAI requires an admin key; invoice CSVs are not present. Azure Monitor now refreshes daily CPU metrics for five MCPP VMs. |
| Cost forecasting | Partial | Current month-end baseline plus daily and weekly horizon estimates. Next-month and annual horizons return insufficient history until 60 and 180 continuous days respectively. |
| Consumption forecasting | Blocked by data | `usage_daily`, an idempotent usage CSV importer, and daily/weekly/monthly/six-month usage forecast API exist; 342 live MCPP VM CPU observations are present; daily, weekly and monthly CPU forecasts are available, while six-month forecasts need at least 180 days. |
| Credit and quota exhaustion | Blocked by data | Credit pool and runway logic exists, with a seven-day alert rule. A verified balance and matching usage or OpenAI costs are required. |
| Budget management | Partial | One $400 Azure subscription budget and eight Azure resource group budgets were read from MCPP. Other groups use a clearly labeled $500 USD app fallback. Forecast risks are shown by resource group. |
| Anomaly detection | Partial | Robust daily spend spikes are detected. Consumption anomaly rules still need implementation and validation. |
| Cost optimization | Blocked by data | Three MCPP VMs are in a low-CPU review queue. Their 28-day cost exposure is shown; potential savings stay at zero until memory, uptime, owner and resize options are validated. Seat activity is absent. |
| Subscription management | Partial | Register and renewal alerts exist, but there are no live renewal dates or software subscription imports. |
| Resource allocation | Partial | Project, department, owner and client attribution API exists. Only 3.18% of resource records have project tags; 0.57% of current-month cost is attributed to projects. |
| Intelligent recommendations | Partial | Evidence-based review queue exists. Scaling and license actions need memory, uptime, ownership and contract data. Infrastructure changes require human approval. |
| Automated reporting | Partial | Local daily, weekly and monthly JSON reports are generated from live costs. The 08:00 Africa/Lusaka scheduled task completed a full MCPP refresh on December 3, with 1,159 unchanged rows on an idempotent rerun. The signed-in machine must remain available. |
| Proactive alerting | Partial | Budget, renewal, anomaly and credit runway rules exist. A provisional pilot digest was sent manually to Alerts Prod on December 3. The original Alerts Prod workflow failed after accepting requests. An authenticated direct workflow accepted two tests, but delivery to the personal Teams chat is unverified. Automatic delivery remains off until the flow run and message are checked. |
| Continuous improvement | Partial | Chronological daily backtests return MAE, WAPE and rolling one-day interval coverage. Monthly WAPE, drift thresholds and retraining need longer reconciled history. |

## Proposed targets and current evidence

| Target | Current evidence |
| --- | --- |
| 100% identified inventory coverage | 95.66% of cost-linked/discovered resource IDs have inventory metadata; completeness across all providers is unmeasured. |
| 95% supported-source collection | MCPP is connected; the required provider/source register is incomplete, so the percentage is unmeasured. |
| Monthly WAPE below 10% | Unmeasured. The available 3.81% WAPE is a **daily one-step backtest**, not monthly accuracy. |
| Credit warning at least 7 days ahead | Rule implemented; no credit balance or matching consumption feed yet. |
| Budget warning at least 7 days ahead | Predicted crossing dates are calculated where data supports them. Lead time target is not yet validated against actual overruns. |
| Renewal warning 30 days ahead | Rule implemented; no live renewal dates yet. |
| Hourly or daily refresh | Daily local task configured. Azure costs can arrive after usage and are provisional during the open billing period. |
| Daily, weekly, monthly reports | Local JSON artifacts generated. Automated Teams delivery is pending workflow run verification. |
| 10–20% potential savings | Unmeasured; CPU is available, but it cannot establish achievable savings; license activity is absent. |

## Data needed next

1. OpenAI organization admin key configured locally, plus a verified credit balance if credits are prepaid.
2. Invoice CSVs, subscription renewal dates, and contractual/seat activity details.
3. Azure VM memory, uptime and other resource utilization or approved usage exports, including units and resource IDs.
4. Project, department, client and owner tags for MCPP resources; cost-only historical resources may require separate mapping.
5. Verify that the new authenticated Workflows webhook posts to Chisanga Kabwe directly; accepted HTTP requests have not been confirmed in Teams yet.
6. At least several months of reconciled source data before accepting monthly forecast accuracy or annual planning outputs.

The Predictions page also provides a client-onboarding scenario using user-entered daily, monthly and one-time costs. It calculates incremental impact without inferring a new client's future demand.
