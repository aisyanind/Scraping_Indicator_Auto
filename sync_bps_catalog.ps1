
# =====================================================
# SCRAPING INDICATOR AUTO
# BPS VARIABLE CATALOG SYNCHRONIZATION
# Domain: 6300 - Kalimantan Selatan
# =====================================================

$ErrorActionPreference = "Stop"

# 1. KONFIGURASI
$domainId = "6300"
$domainName = "Kalimantan Selatan"

$catalogFolder = Join-Path $PSScriptRoot "data\bps"
$outputFile = Join-Path $catalogFolder "bps_indicator_catalog.json"

# Ambil API Key dari environment variable
$apiKey = $env:BPS_API_KEY

if ([string]::IsNullOrWhiteSpace($apiKey)) {
    $apiKey = Read-Host "Masukkan API Key BPS"
}

$apiKey = $apiKey.Trim()

if ([string]::IsNullOrWhiteSpace($apiKey)) {
    throw "API Key tidak boleh kosong."
}

# Endpoint dasar
$baseUrl = "https://webapi.bps.go.id/v1/api/list/model/var/domain/$domainId/key/$apiKey"

# Fungsi mengambil data API menggunakan curl.exe
function Get-BPSResponse {
    param([int]$Page)

    $requestUrl = "${baseUrl}?page=$Page"

    $raw = & curl.exe -fsS --max-time 60 "$requestUrl"

    if ($LASTEXITCODE -ne 0) {
        throw "Request API gagal pada halaman $Page"
    }

    try {
        $result = $raw | ConvertFrom-Json
    }
    catch {
        throw "Respons halaman $Page bukan JSON valid."
    }

    if ($result.status -ne "OK") {
        throw "API BPS mengembalikan status: $($result.status)"
    }

    return $result
}

# 2. MULAI SINKRONISASI
Write-Host "`n============================================" -ForegroundColor Cyan
Write-Host "BPS VARIABLE CATALOG SYNCHRONIZATION" -ForegroundColor Cyan
Write-Host "============================================" -ForegroundColor Cyan

Write-Host "Domain: $domainName"
Write-Host "Domain ID: $domainId"

# Ambil halaman pertama
$first = Get-BPSResponse -Page 1

$totalPages = [int]$first.data[0].pages
$totalData = [int]$first.data[0].total

Write-Host "Total halaman: $totalPages"
Write-Host "Total indikator: $totalData"

$allIndicators = [System.Collections.Generic.List[object]]::new()

# 3. AMBIL SELURUH HALAMAN
for ($page = 1; $page -le $totalPages; $page++) {

    Write-Host "Mengambil halaman $page/$totalPages..." -ForegroundColor Yellow

    if ($page -eq 1) {
        $response = $first
    }
    else {
        Start-Sleep -Seconds 2
        $response = Get-BPSResponse -Page $page
    }

    $pageIndicators = @($response.data[1])

    # Simpan hanya field metadata yang dikirimkan katalog Variable API BPS.
    # Field internal seperti aliases tidak boleh masuk ke katalog hasil sinkronisasi.
    $metadataFields = @(
        'var_id', 'title', 'sub_id', 'sub_name',
        'subcsa_id', 'subcsa_name', 'def', 'notes',
        'vertical', 'unit', 'graph_id', 'graph_name'
    )

    foreach ($indicator in $pageIndicators) {
        $cleanIndicator = [ordered]@{}

        foreach ($field in $metadataFields) {
            if ($indicator.PSObject.Properties.Name -contains $field) {
                $cleanIndicator[$field] = $indicator.$field
            }
        }

        if (-not $cleanIndicator.Contains('var_id')) {
            throw "Indikator pada halaman $page tidak memiliki var_id."
        }

        if ([string]::IsNullOrWhiteSpace([string]$cleanIndicator['title'])) {
            throw "Indikator var_id $($cleanIndicator['var_id']) tidak memiliki title."
        }

        $allIndicators.Add([PSCustomObject]$cleanIndicator)
    }
}

# 4. VALIDASI
Write-Host "`nMemvalidasi hasil..." -ForegroundColor Cyan

if ($allIndicators.Count -ne $totalData) {
    throw "Data tidak lengkap: $($allIndicators.Count)/$totalData"
}

$uniqueIds = @(
    $allIndicators |
    ForEach-Object { [string]$_.var_id } |
    Select-Object -Unique
)

if ($uniqueIds.Count -ne $allIndicators.Count) {
    throw "Ditemukan var_id duplikat."
}

Write-Host "Validasi berhasil!" -ForegroundColor Green

# 5. TAMPILKAN KATALOG
Write-Host "`n============================================" -ForegroundColor Cyan
Write-Host "KATALOG VARIABEL BPS - $domainName" -ForegroundColor Cyan
Write-Host "============================================" -ForegroundColor Cyan

$display = $allIndicators | ForEach-Object {
    [PSCustomObject]@{
        "Variable (Indonesia)" = $_.title
        "Id Var" = $_.var_id
        "Subject" = $_.sub_name
        "Unit" = $_.unit
    }
}

$display |
    Format-Table -AutoSize -Wrap |
    Out-String -Width 220 |
    Write-Host

# 6. SIAPKAN FILE KATALOG
$catalog = [PSCustomObject]@{
    catalog_version = "1.0"
    source = "Badan Pusat Statistik"
    domain_id = $domainId
    domain_name = $domainName
    total_indicators = $allIndicators.Count
    last_sync = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
    indicators = @($allIndicators.ToArray())
}

# 7. SIMPAN LANGSUNG KE FOLDER PROYEK
New-Item -ItemType Directory -Force -Path $catalogFolder | Out-Null

$tempFile = "$outputFile.tmp"

$catalog |
    ConvertTo-Json -Depth 20 |
    Set-Content -LiteralPath $tempFile -Encoding UTF8

# Ganti katalog lama setelah file baru berhasil dibuat
Move-Item -LiteralPath $tempFile -Destination $outputFile -Force

# 8. HASIL AKHIR
Write-Host "`n============================================" -ForegroundColor Green
Write-Host "SINKRONISASI BERHASIL!" -ForegroundColor Green
Write-Host "============================================" -ForegroundColor Green

Write-Host "Domain          : $domainName"
Write-Host "Total indikator : $($allIndicators.Count)"
Write-Host "ID unik         : $($uniqueIds.Count)"
Write-Host "File katalog    : $outputFile"

Write-Host "`nSELESAI!" -ForegroundColor Green
