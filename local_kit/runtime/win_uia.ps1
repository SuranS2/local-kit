param(
    [Parameter(Mandatory=$true)][string]$Action,
    [long]$Hwnd = 0,
    [int]$MaxDepth = 5,
    [int]$MaxNodes = 120,
    [int]$TargetIndex = -1,
    [string]$Value = ""
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes

function Get-ControlTypeShort([System.Windows.Automation.ControlType]$ct) {
    if ($null -eq $ct) { return "Unknown" }
    $prog = $ct.ProgrammaticName
    if ($prog -like "ControlType.*") { return $prog.Substring(12) }
    return $prog
}

function Get-ElementValue([System.Windows.Automation.AutomationElement]$el) {
    try {
        $vp = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {
            return [string]$vp.Current.Value
        }
    } catch {}
    return ""
}

function Collect-UiaNodes {
    param(
        [System.Windows.Automation.AutomationElement]$RootEl,
        [int]$DepthLimit,
        [int]$NodeLimit
    )
    $results = New-Object System.Collections.Generic.List[object]
    $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
    $queue = New-Object System.Collections.Generic.Queue[object]
    $queue.Enqueue(@{ El = $RootEl; Depth = 0 })

    while ($queue.Count -gt 0 -and $results.Count -lt $NodeLimit) {
        $item = $queue.Dequeue()
        $el = $item.El
        $depth = [int]$item.Depth
        try {
            $cur = $el.Current
            $rect = $cur.BoundingRectangle
            $isOff = $cur.IsOffscreen
            $ct = Get-ControlTypeShort $cur.ControlType
            $name = [string]$cur.Name
            $aid = [string]$cur.AutomationId
            $val = Get-ElementValue $el
            $hasBox = (-not [double]::IsInfinity($rect.Width)) -and $rect.Width -gt 0 -and $rect.Height -gt 0

            $interesting = $depth -eq 0 -or (
                -not $isOff -and $hasBox -and (
                    $name -ne "" -or $aid -ne "" -or $val -ne "" -or
                    $ct -in @("Button", "Edit", "ComboBox", "CheckBox", "RadioButton", "MenuItem", "TabItem", "Hyperlink", "ListItem", "TreeItem", "Document")
                )
            )
            if ($interesting) {
                $cx = if ($hasBox) { [int]($rect.X + $rect.Width / 2) } else { 0 }
                $cy = if ($hasBox) { [int]($rect.Y + $rect.Height / 2) } else { 0 }
                $results.Add([pscustomobject]@{
                    index = $results.Count
                    depth = $depth
                    control_type = $ct
                    name = if ($name.Length -gt 120) { $name.Substring(0, 120) } else { $name }
                    automation_id = $aid
                    value = if ($val.Length -gt 120) { $val.Substring(0, 120) } else { $val }
                    enabled = [bool]$cur.IsEnabled
                    focused = [bool]$cur.HasKeyboardFocus
                    rect = if ($hasBox) { @([int]$rect.X, [int]$rect.Y, [int]$rect.Width, [int]$rect.Height) } else { $null }
                    center = if ($hasBox) { @($cx, $cy) } else { $null }
                    _el = $el
                })
            }

            if ($depth -lt $DepthLimit) {
                $child = $walker.GetFirstChild($el)
                $childCount = 0
                while ($null -ne $child -and $childCount -lt 60) {
                    $queue.Enqueue(@{ El = $child; Depth = ($depth + 1) })
                    $child = $walker.GetNextSibling($child)
                    $childCount++
                }
            }
        } catch {}
    }
    return $results
}

if ($Action -eq "inspect_tree") {
    if ($Hwnd -eq 0) {
        Write-Output (@{ ok = $false; error = "Hwnd is required" } | ConvertTo-Json -Compress)
        exit 1
    }
    $winEl = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$Hwnd)
    $nodes = Collect-UiaNodes -RootEl $winEl -DepthLimit $MaxDepth -NodeLimit $MaxNodes
    $cleanNodes = @($nodes | ForEach-Object {
        [pscustomobject]@{
            index = $_.index
            depth = $_.depth
            control_type = $_.control_type
            name = $_.name
            automation_id = $_.automation_id
            value = $_.value
            enabled = $_.enabled
            focused = $_.focused
            rect = $_.rect
            center = $_.center
        }
    })
    Write-Output (@{ ok = $true; hwnd = $Hwnd; count = $cleanNodes.Count; nodes = $cleanNodes } | ConvertTo-Json -Depth 5 -Compress)
}
elseif ($Action -eq "invoke_index" -or $Action -eq "set_value_index") {
    $winEl = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$Hwnd)
    $nodes = Collect-UiaNodes -RootEl $winEl -DepthLimit $MaxDepth -NodeLimit $MaxNodes
    $target = $nodes | Where-Object { $_.index -eq $TargetIndex } | Select-Object -First 1
    if ($null -eq $target) {
        Write-Output (@{ ok = $false; error = "Element index $TargetIndex not found" } | ConvertTo-Json -Compress)
        exit 1
    }
    $el = $target._el
    if ($Action -eq "invoke_index") {
        $done = $false
        $ip = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$ip)) {
            $ip.Invoke()
            $done = $true
        } elseif ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$ip)) {
            $ip.Select()
            $done = $true
        } elseif ($el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$ip)) {
            $ip.Toggle()
            $done = $true
        }
        Write-Output (@{
            ok = $true
            invoked_pattern = $done
            center = $target.center
            control_type = $target.control_type
            name = $target.name
        } | ConvertTo-Json -Compress)
    } else {
        $vp = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {
            $vp.SetValue($Value)
            Write-Output (@{ ok = $true; set_via = "ValuePattern"; name = $target.name } | ConvertTo-Json -Compress)
        } else {
            Write-Output (@{ ok = $false; error = "Element does not support ValuePattern"; center = $target.center } | ConvertTo-Json -Compress)
        }
    }
}
else {
    Write-Output (@{ ok = $false; error = "Unknown action: $Action" } | ConvertTo-Json -Compress)
    exit 1
}
