$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

function Find-Tesseract {
    $candidates = @()
    if ($env:ProgramFiles) {
        $candidates += Join-Path $env:ProgramFiles 'Tesseract-OCR\tesseract.exe'
    }
    if (${env:ProgramFiles(x86)}) {
        $candidates += Join-Path ${env:ProgramFiles(x86)} 'Tesseract-OCR\tesseract.exe'
    }
    if ($env:LOCALAPPDATA) {
        $candidates += Join-Path $env:LOCALAPPDATA 'Programs\Tesseract-OCR\tesseract.exe'
        $candidates += Join-Path $env:LOCALAPPDATA 'Tesseract-OCR\tesseract.exe'
    }
    $command = Get-Command tesseract.exe -ErrorAction SilentlyContinue
    if ($command) {
        $candidates += $command.Source
    }
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Leaf)) {
            return (Resolve-Path -LiteralPath $candidate).Path
        }
    }
    return $null
}

$tesseract = Find-Tesseract
if (-not $tesseract) {
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
    if (-not $winget) {
        Write-Host 'Windows Package Manager was not found.' -ForegroundColor Yellow
        Write-Host 'Install Tesseract from the UB Mannheim download page:'
        Start-Process 'https://github.com/UB-Mannheim/tesseract/wiki'
        exit 2
    }

    Write-Host 'Installing Tesseract OCR...' -ForegroundColor Cyan
    & $winget.Source install --id UB-Mannheim.TesseractOCR -e --accept-source-agreements --accept-package-agreements
    $tesseract = Find-Tesseract
}

if (-not $tesseract) {
    Write-Host 'Tesseract was not found after installation.' -ForegroundColor Red
    Write-Host 'Install it to the default folder and run this installer again.'
    exit 3
}

$dataDirectory = Join-Path $env:LOCALAPPDATA 'ChaosElements\tessdata'
New-Item -ItemType Directory -Force -Path $dataDirectory | Out-Null
$languageFile = Join-Path $dataDirectory 'rus.traineddata'
$languageUrl = 'https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/rus.traineddata'

if (-not (Test-Path -LiteralPath $languageFile -PathType Leaf) -or (Get-Item -LiteralPath $languageFile).Length -lt 500000) {
    Write-Host 'Downloading Russian OCR language data...' -ForegroundColor Cyan
    Invoke-WebRequest -Uri $languageUrl -OutFile $languageFile -UseBasicParsing
}

if ((Get-Item -LiteralPath $languageFile).Length -lt 500000) {
    throw 'The Russian OCR language file is incomplete.'
}

$versionOutput = & $tesseract --version 2>&1
if ($LASTEXITCODE -ne 0) {
    throw 'Tesseract was found but could not be started.'
}

$languageOutput = & $tesseract --list-langs --tessdata-dir $dataDirectory 2>&1
if ($LASTEXITCODE -ne 0 -or (($languageOutput -join "`n") -notmatch '(?m)^\s*rus\s*$')) {
    throw 'Tesseract cannot load rus.traineddata from the installed data folder.'
}

Write-Host ''
Write-Host 'OCR installation completed.' -ForegroundColor Green
Write-Host "Tesseract: $tesseract"
Write-Host "Language data: $languageFile"
Write-Host ($versionOutput | Select-Object -First 1)
Write-Host 'Russian language: available'
