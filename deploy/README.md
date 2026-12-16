# Deploy Cost Management to Azure staging

Deploy a single Linux App Service for The Zig tenant. The container serves React and FastAPI on the same HTTPS origin and starts a background worker. PostgreSQL holds sessions, source coverage, billing rows, scan evidence, decisions, and delivery history. App Service storage holds generated files. The worker runs the daily refresh at 08:00 Africa/Lusaka and forecast scans every six hours.

## Prepare the approved Azure target

Obtain the staging subscription, resource group, region, and app name from Managed Services. Use a Linux App Service plan with Always On and sufficient memory for CPU forecasting, an Azure Container Registry, a separate PostgreSQL Flexible Server database reachable via TLS, and a Key Vault. The App Service needs a managed identity with registry pull and Key Vault secrets access. Use virtual network integration for a private database. Use a PostgreSQL URL with the `postgresql+psycopg` driver and server certificate verification.

Copy [staging.settings.example.json](staging.settings.example.json) to the ignored `staging.settings.json`. Use Key Vault references for database credentials, the Fernet session key, source credentials, and the Teams workflow URL. Generate the session key with the following command and store it through the approved secret management process.

```powershell
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

| Settings | Required evidence |
| --- | --- |
| Azure tenant and `ZIG_AZURE_SUBSCRIPTION_ROSTER` | JSON map of all enabled subscriptions in The Zig tenant and their display names. Grant the app’s Entra service principal read access for Resource Graph, Cost Management, budgets, and Azure Monitor as approved. Compare discovered and expected accounts in Integrations. |
| Microsoft 365 | Grant Microsoft Graph application consent for license assignment reads and the activity report. Privacy masking can stay enabled. The sync stores aggregate seat/activity counts. |
| Azure DevOps | Set `ZIG_AZURE_DEVOPS_ORG` and add the service principal to the organization with permission to read member entitlements. |
| OpenAI and Claude | Supply the approved OpenAI organization Admin API credential and Claude Analytics or Console Admin credential. Where a plan supplies invoices through its billing portal, import a verified invoice CSV with stable row keys and invoice IDs. |
| AI briefs and deployment explanations | Set the existing Azure OpenAI endpoint, API key and deployment settings to an approved Responses API deployment. Reviewers can use verified facts when brief generation is unavailable. |
| Teams | Provide the staging Workflow URL and approved Finance recipient. Keep the scheduled renewal switches at zero until the Workflow run and destination message are confirmed. |

### Register ZigOS sign-in

Use the staging ZigOS authority from the internal ZigOS external app authentication guide. Register `cost-mgmt-monitoring` with `https://<staging-host>/auth/callback` and allow the staging **origin**. Point the launcher to the workspace sign-in entry. Verify that the callback preserves the browser-bound `state` query value alongside the handoff code. The app checks that value before code exchange. Coordinate state forwarding with the ZigOS platform owner if the authority removes it.

| ZigOS role | Permission grants for this app |
| --- | --- |
| App Admin | App Admin on this slug, or all app-scoped grants below |
| Finance | `read workspace`, `manage subscriptions` |
| Owner | `manage owned_records` |
| Department Manager | `read department_costs` |
| Integration Operator | `manage integrations` |

Use `action` followed by `resource` from the table to seed permissions. The app uses `/users/me` for current permissions. For authorities that omit the verified Entra object ID from the profile, set `ZIGOS_ENTRA_SUBJECTS` to a mapping of ZigOS user IDs to verified Entra object IDs. Set `ZIGOS_DEPARTMENT_ASSIGNMENTS` to a mapping of ZigOS user IDs to lists of approved department names. Enter the owner’s verified Entra ID on each contract. Use `ZIG_AZURE_SCOPE_OWNERS` to map Azure risk scope IDs to owners for assigned risk reviews.

### Configure and verify Teams

Use a Power Automate Workflow with an authenticated HTTP request trigger restricted to the source service principal. Accept the app’s `delivery_id`, `recipient`, `stage`, `subscription`, `renewal_date`, and `url` fields. Resolve an Entra object ID to the approved Teams recipient. Post the message, then return HTTP 200 with `delivery_id` and the Teams `message_id`. Workflow retries should deduplicate on `delivery_id`. The app records HTTP 202 as accepted and leaves ambiguous outcomes for workflow-run review. Confirm a staging test using the command below from an environment configured for that staging Workflow. Then enable `ZIG_TEAMS_RENEWAL_ENABLED=1` and `TEAMS_DELIVERY_VERIFIED=1`.

```powershell
python -m backend.daily_job --test-teams-recipient '<approved-test-recipient>'
```

## Build and publish

Run the script from a machine with an authenticated Azure CLI and permission to build an image in the designated registry and update the approved application. Use an immutable release tag such as the reviewed commit SHA.

```powershell
./deploy/staging.ps1 -Subscription '<approved-hosting-subscription>' -ResourceGroup '<staging-group>' -AppName '<staging-app>' -Registry '<registry>' -SettingsFile deploy/staging.settings.json -ImageTag '<reviewed-commit-sha>'
```

The build includes the pinned Chronos model and CPU dependencies. The container applies Alembic migrations under a PostgreSQL lock. The Azure health check uses `/ready`. From a trusted machine with network access to the staging database, point the live environment at that database and transfer the approved local SQLite snapshot before creating new staging contracts.

For a local container build with an approved cached model, pass `--build-context chronos-snapshot=<snapshot-directory>` to Docker. Supply the `config.json` and `model.safetensors` files from the revision pinned in the forecasting adapter.

```powershell
python -m backend.staging_import '<approved-live-snapshot.db>'
python -m backend.staging_import '<approved-live-snapshot.db>' --apply
```

The first command previews counts. The transfer preserves contracts and their activity history, and live connectors populate spend from authoritative sources. Use Integrations to queue the first refresh and Azure forecasts to start the first on-demand forecast. Confirm that every expected Azure subscription is reported, including access gaps.

## Acceptance and rollback

1. Run the backend suite, PostgreSQL migration and backend checks, and frontend build. Play the register, renewal, allocation export, risk decision, and integration workflows on desktop and mobile.
2. In staging, sign in through ZigOS as Finance, Owner, Department Manager, and App Admin. Confirm row and export permissions, owner audit history, callback handling, and logout.
3. Compare representative spend and license rows with each provider. Verify Azure totals across all enabled subscriptions, same-currency comparisons, invoice preview and reconciliation, and a runway estimate backed by a current verified balance.
4. Verify one posted Teams test, check the app delivery receipt, and confirm scheduled worker completion and integration freshness after a restart.
5. Record the deployed image tag, database migration, provider evidence, request latency, and estimated Azure operating cost. Keep the prior image tag and a pre-upgrade database backup. To roll back an image, use the same script with `-SkipBuild` and the prior compatible tag. Restore the staging database from its backup if the earlier release requires the previous schema.
