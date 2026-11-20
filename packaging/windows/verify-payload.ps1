param([Parameter(Mandatory=$true)][string]$PayloadPath, [Parameter(Mandatory=$true)][string]$PythonPath)
. "$PSScriptRoot\common.ps1"
Invoke-Checked $PythonPath @("$PSScriptRoot\payload.py", 'verify', '--root', $PayloadPath)
