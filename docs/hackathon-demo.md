# ZigOS Cost Mgmt Monitoring demo

Open the demo at `http://127.0.0.1:8001` after running `scripts/run_demo.ps1` from the repository root. Start on **Overview**.

| Time | Story | Demo action |
| --- | --- | --- |
| 0:00–1:30 | COST-003 | Compare monthly and annual commitments. Filter to Microsoft, switch to grouping by department, and export the filtered CSV. Point out the estimated and confirmed split and the missing cost count. |
| 1:30–3:00 | COST-001 | Register an active software subscription with an owner, a category, and monthly per-seat pricing. Enter a renewal due within 14 days with a 14-day reminder. Open the saved record and its activity history. |
| 3:00–4:30 | COST-002 | Open **Renewals** and follow the in-app reminder back to the subscription. Record **Review needed** and then **Renew**. Show the recorded decisions and the Claude Team example with an overdue decision. |
| 4:30–5:30 | COST-004 | Open **Overview → Review flagged records**. Edit **Claude Team** to assign an owner and save its review. Reopen the flagged list to show that the repaired record cleared. |
| 5:30–7:00 | Forecast and roadmap | Open **Cloud spend** to show the Azure forecast and model evidence. Open **Coming soon → Predictive AI** to show how early warnings could help owners act on budget, credit and renewal risks. |

The sample workspace includes Microsoft 365, Azure DevOps, OpenAI, Claude and other software subscriptions. Azure cloud usage appears on **Cloud spend**. The seed generates renewal dates relative to its first run and never inserts sample records into the live database.

## Business case

Use measured inputs in the pitch. As an illustration, reviewing 25 subscriptions at five minutes each takes about 2.1 hours per review. Saving three minutes per subscription would save 1.25 hours per review or 15 hours per year at a monthly cadence. Replace these assumptions with a timed finance workflow and approved internal rates. Measure load time and operating cost on the production setup before presenting those as judging figures.

## Production judging gate

The hackathon brief calls for a reviewed merge, a production URL, verified Zig records, enforced role permissions, and a rollback procedure. This repository provides a local demo and reads authorized MCPP costs from a separate live database. The sample software costs and owners need verified records before production judging. Shared ZigOS sign-in and in-app access controls, tenant-approved hosting and external owner notifications remain follow-up work. The ARM repository at revision `4b81557` informed the review workflow, record-level decisions and audit trail.

For a local rollback of the subscription schema, retain an SQLite backup created before the migration and stop the API and scheduled job before restoring it. The backup predates subsequent changes, so export or preserve newer records before any restore.
