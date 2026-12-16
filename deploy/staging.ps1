param(
    [Parameter(Mandatory)][string]$Subscription,
    [Parameter(Mandatory)][string]$ResourceGroup,
    [Parameter(Mandatory)][string]$AppName,
    [Parameter(Mandatory)][string]$Registry,
    [Parameter(Mandatory)][string]$SettingsFile,
    [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$')][string]$ImageTag,
    [switch]$SkipBuild
)

$ErrorActionPreference = 'Stop'

function Invoke-Azure {
    & az @args --only-show-errors
    if ($LASTEXITCODE -ne 0) { throw "Azure CLI failed while running $($args[0]) $($args[1])." }
}

$settingsPath = (Resolve-Path -LiteralPath $SettingsFile).Path
$releaseSettings = @{}
$settingsObject = Get-Content -LiteralPath $settingsPath -Raw | ConvertFrom-Json
foreach ($property in $settingsObject.PSObject.Properties) { $releaseSettings[$property.Name] = $property.Value }
foreach ($setting in @('DATABASE_URL', 'ZIG_SESSION_KEY')) {
    if ($releaseSettings[$setting] -notmatch '^@Microsoft\.KeyVault\(') { throw "Use a Key Vault reference for $setting." }
}
foreach ($setting in @('ZIG_PUBLIC_ORIGIN', 'ZIGOS_API_BASE_URL', 'ZIGOS_FRONTEND_BASE_URL', 'ZIGOS_APP_SLUG', 'ZIG_AZURE_TENANT_ID', 'ZIG_AZURE_SUBSCRIPTION_ROSTER')) {
    if ([string]::IsNullOrWhiteSpace($releaseSettings[$setting])) { throw "Set $setting in the staging settings file." }
}
foreach ($setting in @('MSAI_AZURE_CLIENT_SECRET', 'OPENAI_ADMIN_KEY', 'ANTHROPIC_ANALYTICS_KEY', 'AZURE_OPENAI_API_KEY', 'ZIG_TEAMS_RENEWAL_WORKFLOW_URL', 'ZIG_RENEWALS_TEAMS_WEBHOOK_URL', 'ZIG_INTEGRATIONS_KEY')) {
    if ($releaseSettings[$setting] -and $releaseSettings[$setting] -notmatch '^@Microsoft\.KeyVault\(') {
        throw "Use a Key Vault reference for $setting."
    }
}

$app = Invoke-Azure webapp show --subscription $Subscription --resource-group $ResourceGroup --name $AppName --output json | ConvertFrom-Json
if (!$app.reserved) { throw 'The staging target must be a Linux App Service app.' }
if (!$app.identity.principalId) { throw 'Enable the staging app managed identity and grant it registry and Key Vault access.' }
$origin = [Uri]$releaseSettings['ZIG_PUBLIC_ORIGIN']
if ($origin.Scheme -ne 'https' -or $origin.Authority -notin $app.enabledHostNames -or $origin.AbsolutePath -ne '/') {
    throw 'ZIG_PUBLIC_ORIGIN must be an HTTPS origin assigned to the selected staging App Service.'
}
$registryHost = Invoke-Azure acr show --subscription $Subscription --name $Registry --query loginServer --output tsv
$image = "zig-cost-management:${ImageTag}"

if (!$SkipBuild) {
    Push-Location (Join-Path $PSScriptRoot '..')
    try {
        Invoke-Azure acr build --subscription $Subscription --registry $Registry --image $image --file Dockerfile .
    } finally { Pop-Location }
}

Invoke-Azure webapp config appsettings set --subscription $Subscription --resource-group $ResourceGroup --name $AppName --settings "@$settingsPath" WEBSITES_PORT=8000 WEBSITES_ENABLE_APP_SERVICE_STORAGE=true ZIG_HOSTED=1 ZIG_DATA_MODE=live ZIG_EXTERNAL_WORKER=1 --output none
Invoke-Azure resource update --subscription $Subscription --ids "$($app.id)/config/web" --set properties.acrUseManagedIdentityCreds=true properties.healthCheckPath=/ready --output none
Invoke-Azure webapp config set --subscription $Subscription --resource-group $ResourceGroup --name $AppName --always-on true --output none
Invoke-Azure webapp update --subscription $Subscription --resource-group $ResourceGroup --name $AppName --https-only true --output none
Invoke-Azure webapp config container set --subscription $Subscription --resource-group $ResourceGroup --name $AppName --container-image-name "$registryHost/$image" --container-registry-url "https://$registryHost" --output none

$ready = $false
for ($attempt = 0; $attempt -lt 30; $attempt++) {
    try {
        $health = Invoke-RestMethod -Uri "$($origin.GetLeftPart([UriPartial]::Authority))/ready" -TimeoutSec 8
        if ($health.status -eq 'ready') { $ready = $true; break }
    } catch { Start-Sleep -Seconds 10 }
}
if (!$ready) { throw 'The staging readiness probe did not pass. Check App Service logs, database connectivity, migrations, and Key Vault references.' }
Write-Output "Staging ready at $($origin.GetLeftPart([UriPartial]::Authority))"
