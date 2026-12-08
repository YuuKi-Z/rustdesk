$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_REPOSITORY -ne 'YuuKi-Z/rustdesk') {
    throw 'This preparation is restricted to a disposable hosted test runner.'
}
$qa = New-Item -ItemType Directory -Path (Join-Path $env:RUNNER_TEMP 'rd-audio-peer')
function Download([string]$uri, [string]$destination, [string]$sha256) {
    curl.exe --fail --silent --show-error --location --retry 3 $uri --output $destination
    if ($LASTEXITCODE -ne 0 -or (Get-FileHash -LiteralPath $destination).Hash -ne $sha256) { throw "Invalid download: $destination" }
}
$msi = Join-Path $qa 'stock.msi'
Download 'https://github.com/rustdesk/rustdesk/releases/download/1.5.5/rustdesk-1.5.5-x86_64.msi' $msi 'ce62a2b8a9071c295eb7a8661854005caeca502a27d99fee377ebc5e775efa8b'
$install = Start-Process msiexec -ArgumentList "/a `"$msi`" /qn TARGETDIR=`"$qa\stock-msi`"" -PassThru -Wait
if ($install.ExitCode) { throw "Stock administrative image failed: $($install.ExitCode)" }
$stock = (Get-ChildItem "$qa\stock-msi" -Recurse -File -Filter rustdesk.exe | Select-Object -First 1).FullName
if (!(Test-Path -LiteralPath $stock -PathType Leaf)) {throw 'Missing stock viewer'}
if ($env:HOST_RUN) {
    gh run download $env:HOST_RUN --repo $env:GITHUB_REPOSITORY --name "windows-x64-audio-test-$env:HOST_COMMIT" --dir "$qa\host"
    if ($LASTEXITCODE) { throw 'Feature artifact unavailable' }
} else {
    Copy-Item -LiteralPath (Split-Path -Parent $stock) -Destination "$qa\host" -Recurse
}
$hostExe = (Get-ChildItem "$qa\host" -Recurse -File -Filter rustdesk.exe | Select-Object -First 1).FullName
if (!(Test-Path -LiteralPath $hostExe -PathType Leaf)) {throw 'Missing host'}
"QA_HOST=$hostExe" | Out-File $env:GITHUB_ENV -Append
"QA_STOCK=$stock" | Out-File $env:GITHUB_ENV -Append
"QA_DIR=$qa" | Out-File $env:GITHUB_ENV -Append
$foreign = '0.0.0.0-126.255.255.255','128.0.0.0-255.255.255.255','::2-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff'
foreach ($exe in @($stock,$hostExe,(Join-Path $env:ProgramFiles 'RustDesk\RustDesk.exe'))) {
    foreach ($direction in @('Inbound','Outbound')) {
        New-NetFirewallRule -DisplayName "E2E local peer $direction" -Profile Any -Direction $direction -Program $exe -RemoteAddress $foreign -Action Block | Out-Null
    }
}
Start-Service AudioEndpointBuilder,Audiosrv
$drivers = @(Get-CimInstance Win32_SoundDevice | Where-Object ConfigManagerErrorCode -eq 0)
if (!$drivers) {
    Download 'https://github.com/duncanthrax/scream/releases/download/3.6/Scream3.6.zip' "$qa\Scream.zip" '25ea5e778b4e6995a98d448b9b5f6d321f681663f1aeeec69d8e63183d008b19'
    Expand-Archive "$qa\Scream.zip" "$qa\Scream"
    $cert = (Get-AuthenticodeSignature "$qa\Scream\Install\driver\Scream.sys").SignerCertificate
    if (!$cert) {throw 'Missing virtual driver signature'}
    $store = [System.Security.Cryptography.X509Certificates.X509Store]::new('TrustedPublisher','LocalMachine')
    $store.Open('ReadWrite')
    try {$store.Add($cert)} finally {$store.Close()}
    $settings = 'HKLM:\SYSTEM\CurrentControlSet\Services\Scream\Options'
    New-Item $settings -Force | Out-Null
    New-ItemProperty $settings -Name UnicastIPv4 -Value '127.0.0.1' -PropertyType String -Force | Out-Null
    New-ItemProperty $settings -Name UnicastPort -Value 4010 -PropertyType DWord -Force | Out-Null
    & "$qa\Scream\Install\helpers\devcon.exe" install "$qa\Scream\Install\driver\Scream.inf" '*Scream'
    if ($LASTEXITCODE -gt 1) {throw 'Virtual audio device installation failed'}
    Start-Sleep 2
}
Get-CimInstance Win32_SoundDevice | Select-Object Name,ConfigManagerErrorCode | Format-Table
$sample = New-Item -ItemType Directory -Path "$qa\meter"
foreach ($name in 'ApplicationLoopback.sln','ApplicationLoopback.vcxproj','ApplicationLoopback.cpp','Common.h','LoopbackCapture.cpp','LoopbackCapture.h','packages.config') {
    $url = "https://raw.githubusercontent.com/microsoft/Windows-classic-samples/434f6002bdf9cf9829406c3ff2b33387982d6168/Samples/ApplicationLoopback/cpp/$name"
    curl.exe --fail --silent --show-error --location --retry 2 $url --output "$sample\$name"
    if($LASTEXITCODE) {throw "Could not get $name"}
}
Push-Location $sample
try {
    nuget restore ApplicationLoopback.sln -NonInteractive
    if($LASTEXITCODE) {throw 'Meter dependencies failed'}
    $vs = & "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe" -latest -property installationPath
    & "$vs\MSBuild\Current\Bin\MSBuild.exe" ApplicationLoopback.sln /nologo /v:minimal /p:Configuration=Release /p:Platform=x64 /p:PlatformToolset=v143 /p:WindowsTargetPlatformVersion=10.0
    if($LASTEXITCODE) {throw 'Meter build failed'}
} finally {Pop-Location}
$meter = (Get-ChildItem $sample -Recurse -File -Filter ApplicationLoopback.exe | Select-Object -First 1).FullName
"QA_METER=$meter" | Out-File $env:GITHUB_ENV -Append
& "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo "/out:$qa\tones.exe" "$PSScriptRoot\TonePlayer.cs"
if($LASTEXITCODE) {throw 'Could not build tone generator'}
