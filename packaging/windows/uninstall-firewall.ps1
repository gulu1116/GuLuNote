[CmdletBinding(SupportsShouldProcess=$true)]
param([Parameter(Mandatory=$true)][string]$AppRoot)
$ErrorActionPreference='Stop'
$Prefix=[IO.Path]::GetFullPath($AppRoot).TrimEnd('\')+'\'
foreach ($Rule in Get-NetFirewallRule -PolicyStore PersistentStore) {
    if ($Rule.DisplayName -notmatch '^GuLuNote-[a-f0-9-]{36}$') {continue}
    $Filter=$Rule | Get-NetFirewallApplicationFilter
    $Program=[Environment]::ExpandEnvironmentVariables($Filter.Program)
    if (-not [IO.Path]::IsPathRooted($Program)) {continue}
    $Program=[IO.Path]::GetFullPath($Program)
    if ($Program.StartsWith($Prefix,[StringComparison]::OrdinalIgnoreCase) -and $PSCmdlet.ShouldProcess($Rule.DisplayName,'Remove GuLuNote LAN firewall rule')) {
        $Rule | Remove-NetFirewallRule -Confirm:$false
    }
}
