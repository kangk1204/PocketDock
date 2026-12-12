$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$asset = Join-Path $env:TEMP "pocketdock-uv-$PID.zip"
try {
    curl.exe -fsSL --retry 3 https://github.com/astral-sh/uv/releases/download/0.13.14/uv-x86_64-pc-windows-msvc.zip -o $asset
    if ($LASTEXITCODE -ne 0 -or (Get-FileHash $asset).Hash -ne '6590eab7ee7abf178b34ac8213e3b9ecff61c79c04a4f84cc381481cd0269113') { throw 'uv verification failed' }
    Expand-Archive $asset -DestinationPath "$asset.dir" -Force
    Copy-Item "$asset.dir/uv.exe" . -Force
    New-Item -ItemType Directory -Path ../dist -Force | Out-Null
    Copy-Item ../docs/QuickStart-*.pdf,../docs/Release-Notes.md -Destination ../dist -Force
    $licenses = @('uv-LICENSE.txt','../tools/Vina-LICENSE','../static/vendor/molstar-5.13.1/LICENSE','../static/vendor/3Dmol-LICENSE','../static/vendor/3Dmol-min.js.LICENSE.txt')
    Get-Content $licenses | Set-Content ../dist/Third-Party-Notices.txt -Encoding UTF8
    & "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" PocketDock.iss
    if ($LASTEXITCODE) { throw 'Inno Setup failed' }
    Get-ChildItem ../dist -File | Where-Object Name -ne SHA256SUMS.txt | ForEach-Object {
        "$((Get-FileHash $_.FullName).Hash)  $($_.Name)"
    } | Set-Content ../dist/SHA256SUMS.txt -Encoding ascii
} finally {
    Remove-Item $asset, "$asset.dir" -Recurse -Force -ErrorAction SilentlyContinue
}
