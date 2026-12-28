param(
    [switch]$WorkbenchStatus,
    [switch]$WorkbenchStop
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Push-Location $ProjectRoot
try {
    if (-not (Get-Command mise -ErrorAction SilentlyContinue)) {
        throw "mise is required. Install it from https://mise.jdx.dev/."
    }
    $Task = if ($WorkbenchStop) {
        "workbench:stop"
    } elseif ($WorkbenchStatus) {
        "workbench:status"
    } else {
        "workbench:start"
    }
    mise run $Task
    if ($LASTEXITCODE -ne 0) { throw "Workbench command failed: $Task" }
} finally {
    Pop-Location
}
