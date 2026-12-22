param(
    [switch]$BuildImages,
    [string]$RuntimeSource,
    [string]$ProxyUrl
)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$backend = Join-Path $root 'tool_sim_back/tool_sim_back'
$bundle = Join-Path $PSScriptRoot 'bundle'
New-Item -ItemType Directory -Force $bundle | Out-Null
Copy-Item -LiteralPath (Join-Path $root 'compose.yaml') -Destination $bundle
Copy-Item -LiteralPath (Join-Path $root '.env.example') -Destination $bundle
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'README.md') -Destination $bundle
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'verify-container.py') -Destination $bundle
if (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'VERIFICATION.md')) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'VERIFICATION.md') -Destination $bundle
}
$folders = @{
    'data' = (Join-Path $backend 'data/kline-data')
    'five-year-data' = (Join-Path $root 'benchmark-data/baostock-qfq-2020-2024')
    'custom_modes' = (Join-Path $backend 'custom_modes')
    'model-images' = (Join-Path $backend 'few_shot_learning/version525/data/Images')
    'public' = (Join-Path $backend 'public')
}
foreach ($entry in $folders.GetEnumerator()) {
    $destination = Join-Path $bundle "runtime/$($entry.Key)"
    New-Item -ItemType Directory -Force $destination | Out-Null
    if (Test-Path -LiteralPath $entry.Value) {
        Get-ChildItem -LiteralPath $entry.Value -Force |
            Copy-Item -Destination $destination -Recurse -Force
    }
}
$state = Join-Path $bundle 'runtime/state'
$weights = Join-Path $bundle 'runtime/weights'
New-Item -ItemType Directory -Force $state, $weights | Out-Null
foreach ($name in 'modeListSelf.json', 'brush_history.json') {
    $source = Join-Path $backend $name
    if (Test-Path -LiteralPath $source) { Copy-Item -LiteralPath $source -Destination $state }
}
Get-ChildItem -LiteralPath $backend -File |
    Where-Object { $_.Extension -in '.pt', '.pth' } |
    Copy-Item -Destination $weights -Force
if ($RuntimeSource) {
    $source = (Resolve-Path -LiteralPath $RuntimeSource).Path
    $target = (Resolve-Path -LiteralPath (Join-Path $bundle 'runtime')).Path
    if ($source.TrimEnd('\', '/') -ne $target.TrimEnd('\', '/')) {
        Get-ChildItem -LiteralPath $source -Force |
            Copy-Item -Destination $target -Recurse -Force
    }
}
if ($BuildImages) {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw 'Docker is unavailable. Install/start Docker Desktop with Linux containers first.'
    }
    Push-Location $root
    $oldHttpProxy = $env:HTTP_PROXY
    $oldHttpsProxy = $env:HTTPS_PROXY
    try {
        if ($ProxyUrl) {
            $env:HTTP_PROXY = $ProxyUrl
            $env:HTTPS_PROXY = $ProxyUrl
        }
        if (-not (Test-Path -LiteralPath (Join-Path $root '.env'))) {
            throw 'Create a root .env from .env.example and set DEEPSEEK_API_KEY before building.'
        }
        $dockerPlatform = & docker info --format '{{.OSType}}'
        if ($LASTEXITCODE -ne 0) { throw 'Docker engine is unavailable. Start Docker Desktop first.' }
        if ($dockerPlatform.Trim() -ne 'linux') { throw 'Switch Docker Desktop to Linux containers.' }
        & docker compose config --quiet
        if ($LASTEXITCODE -ne 0) { throw 'Compose configuration is invalid' }
        & docker compose --env-file .env.example build
        if ($LASTEXITCODE -ne 0) { throw 'Image build failed' }
        & docker image save -o (Join-Path $bundle 'images.tar') stock-system-backend:latest stock-system-frontend:latest
        if ($LASTEXITCODE -ne 0) { throw 'Image export failed' }
        $archiveHash = (Get-FileHash -LiteralPath (Join-Path $bundle 'images.tar') -Algorithm SHA256).Hash.ToLowerInvariant()
        "$archiveHash  images.tar" | Set-Content -LiteralPath (Join-Path $bundle 'SHA256SUMS') -Encoding ascii
    } finally {
        $env:HTTP_PROXY = $oldHttpProxy
        $env:HTTPS_PROXY = $oldHttpsProxy
        Pop-Location
    }
}
Write-Output "Prepared: $bundle"
$fiveYearCount = @(Get-ChildItem -LiteralPath (Join-Path $bundle 'runtime/five-year-data') -Filter '*.csv').Count
$modelCount = @(Get-ChildItem -LiteralPath (Join-Path $bundle 'runtime/custom_modes') -Filter '*_yolo.pt').Count
Write-Output "Runtime data: $fiveYearCount five-year stocks; $modelCount YOLO models"
if ($fiveYearCount -lt 1000) { Write-Warning 'The default 1000-stock pool requires separately transferred five-year data.' }
Write-Output 'Secrets are excluded. Create .env from .env.example on the server.'
Write-Output 'With images.tar present, start with: docker compose up -d --no-build --pull never'
