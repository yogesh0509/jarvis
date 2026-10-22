Set-Location $PSScriptRoot

# Runs main.py, and -- only after a quit that the sleep task asked for --
# waits in this same terminal for the machine to wake and runs a fresh
# main.py here, rather than the wake task opening a second window next to
# this one. Every Python process still exits on sleep and a brand-new one
# starts on wake (see scheduler/README.md's "One terminal across sleep");
# only the console survives. Any other exit -- `jarvis quit`, a crash, a
# single-instance stand-down -- ends the loop at a prompt, as it always
# has, and the next wake opens a new window.
#
# Two named events (Local\ = this logon session, which is where the
# InteractiveToken tasks run too):
#   Local\JarvisSleepQuit  exists for this script's life; "Jarvis Quit On
#                          Sleep" sets it just before `quit silent`, so a
#                          set event at exit means the exit was for sleep.
#   Local\JarvisWake       exists only while waiting here for the wake;
#                          scheduler\restart_on_wake.ps1 sets it.
$sleepQuit = New-Object System.Threading.EventWaitHandle($false, 'ManualReset', 'Local\JarvisSleepQuit')
try {
    while ($true) {
        [void]$sleepQuit.Reset()
        & '.\.venv\Scripts\python.exe' main.py
        if (-not $sleepQuit.WaitOne(0)) { break }

        $wake = New-Object System.Threading.EventWaitHandle($false, 'AutoReset', 'Local\JarvisWake')
        try {
            Write-Host ''
            Write-Host 'Quit for sleep -- starting again in this window on wake.'
            # Polled, not a bare WaitOne(): that blocks Ctrl+C until it returns.
            while (-not $wake.WaitOne(500)) { }
        }
        finally {
            $wake.Dispose()
        }
        Clear-Host
    }
}
finally {
    $sleepQuit.Dispose()
}
