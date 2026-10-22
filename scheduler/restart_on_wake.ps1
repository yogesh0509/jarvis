<#
.SYNOPSIS
    The "Jarvis Restart On Wake" task's action: start a fresh Jarvis in
    the terminal it quit from, or in a new one if there is no such
    terminal.

.DESCRIPTION
    launch.ps1 (the Jarvis terminal profile's command) waits in place
    after a sleep-triggered quit, holding Local\JarvisWake open; setting
    that event makes it run main.py again in the same window. Three cases:

    - No Jarvis terminal at all (Local\JarvisSleepQuit doesn't exist --
      the window was closed, or Jarvis was started some other way): open
      a new one, exactly as this task always did.
    - A Jarvis terminal whose Jarvis never quit for sleep (event not set
      -- e.g. no Kernel-Power 42 was emitted, see README's caveats): do
      nothing. It is still running; a second launch here would only hit
      the single-instance mutex and stand down, which is what it used to
      do.
    - A Jarvis terminal that quit for sleep: wait for it to reach its
      wait (the outgoing process can still be finishing its teardown --
      see README's "Why the wake task has a delay"), then signal it. If
      it never gets there, fall back to a new window rather than leave
      nothing running.

.EXAMPLE
    .\scheduler\restart_on_wake.ps1 -WtExe "$env:LOCALAPPDATA\Microsoft\WindowsApps\wt.exe"
#>
param(
    [string] $WtExe = "$env:LOCALAPPDATA\Microsoft\WindowsApps\wt.exe",

    # How long a terminal that quit for sleep gets to reach its wait.
    # Counted after the task's own 15s delay.
    [int] $HandoffWaitSeconds = 60
)

function Start-NewTerminal {
    # -F before -p, always: the other order silently launches nothing
    # (DECISIONS.md, "Voice replies and terminal theming").
    & $WtExe -F -p Jarvis
}

$sleepQuit = $null
if (-not [System.Threading.EventWaitHandle]::TryOpenExisting('Local\JarvisSleepQuit', [ref]$sleepQuit)) {
    Start-NewTerminal
    return
}

try {
    if (-not $sleepQuit.WaitOne(0)) { return }

    $deadline = (Get-Date).AddSeconds($HandoffWaitSeconds)
    while ((Get-Date) -lt $deadline) {
        $wake = $null
        if ([System.Threading.EventWaitHandle]::TryOpenExisting('Local\JarvisWake', [ref]$wake)) {
            try { [void]$wake.Set() } finally { $wake.Dispose() }
            return
        }
        Start-Sleep -Milliseconds 250
    }
    Start-NewTerminal
}
finally {
    $sleepQuit.Dispose()
}
