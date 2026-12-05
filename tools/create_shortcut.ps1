$ErrorActionPreference = 'Stop'
$readerFolder = Split-Path -Parent $PSScriptRoot
$readerDesktop = [Environment]::GetFolderPath('Desktop')
$readerShell = New-Object -ComObject WScript.Shell
$readerLinkPath = Join-Path $readerDesktop 'DFO Reader.lnk'
$readerTarget = Join-Path $env:SystemRoot 'System32\wscript.exe'
$readerArgument = '"' + (Join-Path $readerFolder 'DFO Reader.vbs') + '"'
if (Test-Path -LiteralPath $readerLinkPath) {
    $existingLink = $readerShell.CreateShortcut($readerLinkPath)
    if ($existingLink.Arguments -ne $readerArgument) {
        $readerLinkPath = Join-Path $readerDesktop 'DFO Reader (Resource Viewer).lnk'
    }
}
$readerShortcut = $readerShell.CreateShortcut($readerLinkPath)
$readerShortcut.TargetPath = $readerTarget
$readerShortcut.Arguments = $readerArgument
$readerShortcut.WorkingDirectory = $readerFolder
$readerShortcut.IconLocation = (Join-Path $readerFolder 'assets\app-pot.ico') + ',0'
$readerShortcut.Description = 'DFO read-only character and animation resource viewer'
$readerShortcut.Save()
$check = $readerShell.CreateShortcut($readerLinkPath)
if ($check.TargetPath -ne $readerTarget -or $check.Arguments -ne $readerArgument -or
    $check.IconLocation -ne $readerShortcut.IconLocation -or $check.WorkingDirectory -ne $readerFolder) {
    throw 'Desktop shortcut verification failed.'
}
Write-Output $readerLinkPath
