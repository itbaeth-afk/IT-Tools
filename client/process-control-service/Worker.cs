using System.Diagnostics;
using System.Management;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;

namespace ProcessControlService;

// Runs as LocalSystem from boot, always on - it only *acts* when rules.json says enabled=true.
// This replaced an earlier design that launched an elevated PowerShell script on demand via UAC;
// that pattern (hidden window, -ExecutionPolicy Bypass, killing other processes) is exactly the
// behavioral signature antivirus heuristics flag as suspicious. A properly registered, compiled
// Windows Service doing the same thing natively via System.Management reads as normal software.
//
// Talks to the (unprivileged, per-user) Electron dashboard purely through files under
// %ProgramData%\ITAssetSync\ProcessControl\ - a LocalSystem service and a normal user session
// can't share stdio, and LocalSystem has no meaningful "user profile" to put per-user files in
// anyway, so a machine-wide ProgramData location is the correct shared spot (not the dashboard's
// own per-user userData folder).
public class Worker : BackgroundService
{
    private readonly ILogger<Worker> _logger;
    private readonly string _rulesPath;
    private readonly string _eventsPath;
    private readonly string _heartbeatPath;
    private readonly JsonSerializerOptions _jsonOptions = new(JsonSerializerOptions.Web);

    private ManagementEventWatcher? _watcher;
    private bool _startFailureLogged;

    // Tracks PIDs killed by Evaluate() for a short window after the kill, keyed by PID with the
    // kill timestamp - lets a *child* process spawned by an already-blocked parent get killed too,
    // even if the child's own path/command-line would otherwise look trusted on its own. Added
    // after a real gap: a self-relaunching installer's launcher stub was correctly evaluated and
    // killed (the notification fired), but it had already spawned its real installer as a
    // separate child process - a new PID with its own ETW start event - before the kill landed,
    // and that child was never itself blocked because Process.Kill() only ever touched the
    // parent's PID. Pruned lazily (see IsChildOfRecentlyBlocked()) rather than on a timer - the
    // dictionary only grows by one entry per actual block, which is rare.
    private readonly System.Collections.Concurrent.ConcurrentDictionary<int, long> _recentlyBlockedPids = new();
    private static readonly TimeSpan RecentlyBlockedWindow = TimeSpan.FromSeconds(15);

    // Cache of the last-parsed rules.json, keyed off its last-write-time - avoids a full
    // File.ReadAllText + JSON parse on every single process start on the machine (this fires for
    // every process, not just ones that end up blocked). Re-read only when the file actually
    // changed since the last check.
    private ProcessControlRules? _cachedRules;
    private DateTime _cachedRulesWriteTimeUtc = DateTime.MinValue;

    // Built once per rules-cache-load (see LoadRules()), not per process launch - a plain
    // Dictionary lookup keyed by the canonicalized path, so the component-modified check in
    // Evaluate() costs nothing beyond that lookup + one FileInfo stat, no matter how many
    // components are tracked.
    private Dictionary<string, ApprovedComponent> _cachedComponentsByPath = new();

    public Worker(ILogger<Worker> logger)
    {
        _logger = logger;

        var dataDir = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),
            "ITAssetSync",
            "ProcessControl");
        Directory.CreateDirectory(dataDir);
        GrantAuthenticatedUsersAccess(dataDir);

        _rulesPath = Path.Combine(dataDir, "rules.json");
        _eventsPath = Path.Combine(dataDir, "events.jsonl");
        _heartbeatPath = Path.Combine(dataDir, "heartbeat.json");
    }

    private void GrantAuthenticatedUsersAccess(string dir)
    {
        // *S-1-5-11 is the well-known SID for "Authenticated Users" - using the raw SID
        // instead of the localized group name keeps this correct on non-English Windows.
        try
        {
            var psi = new ProcessStartInfo("icacls.exe", $"\"{dir}\" /grant *S-1-5-11:(OI)(CI)M")
            {
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true
            };
            using var process = Process.Start(psi);
            process?.WaitForExit(5000);
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Could not grant Authenticated Users access to {Dir}", dir);
        }
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        var watcherStarted = TryStartWatcher();

        while (!stoppingToken.IsCancellationRequested)
        {
            if (!watcherStarted)
            {
                // Win32_ProcessStartTrace needs Administrator/SYSTEM rights. This should never
                // stay false in production (the service runs as LocalSystem), but retry rather
                // than giving up forever in case WMI wasn't ready yet this early in boot.
                watcherStarted = TryStartWatcher();
            }
            WriteHeartbeat(watcherStarted ? "active" : "failed");
            try
            {
                await Task.Delay(TimeSpan.FromSeconds(5), stoppingToken);
            }
            catch (TaskCanceledException)
            {
                // normal on shutdown
            }
        }

        _watcher?.Stop();
        _watcher?.Dispose();
    }

    private bool TryStartWatcher()
    {
        if (_watcher is not null) return true;
        try
        {
            var query = new WqlEventQuery("SELECT * FROM Win32_ProcessStartTrace");
            var watcher = new ManagementEventWatcher(query);
            watcher.EventArrived += OnProcessStarted;
            watcher.Start();
            _watcher = watcher;
            _logger.LogInformation("Process Control watcher started.");
            DebugLog("Watcher started successfully.");
            return true;
        }
        catch (Exception ex)
        {
            if (!_startFailureLogged)
            {
                _logger.LogError(ex, "Failed to start the Win32_ProcessStartTrace watcher (needs Administrator/SYSTEM rights). Will keep retrying.");
                _startFailureLogged = true;
            }
            return false;
        }
    }

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr OpenProcess(uint dwDesiredAccess, bool bInheritHandle, int dwProcessId);

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern bool QueryFullProcessImageName(IntPtr hProcess, uint dwFlags, StringBuilder lpExeName, ref uint lpdwSize);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CloseHandle(IntPtr hObject);

    private const uint PROCESS_QUERY_LIMITED_INFORMATION = 0x1000;

    // A real bug hit on a real machine: two 32-bit installers (K-Lite, Advanced IP Scanner) both
    // ran to completion despite Enabled=true and correct rules, while 64-bit processes
    // (powershell.exe, rcedit-x64.exe) were blocked correctly in the same session -
    // events.jsonl never recorded even one blocked attempt for either 32-bit installer, meaning
    // Evaluate() was genuinely returning "not blocked", not a kill silently failing. The original
    // WMI-based lookup (a single Win32_Process query after a fixed sleep, later retried with
    // backoff) goes through the WinMgmt provider host, which is measurably slower and less
    // predictable than reading the path directly - and a self-extracting/relaunching installer's
    // *initial* stub process can exit well within that window, handing off to a child process
    // before any WMI query - retried or not - ever gets a chance to see it. QueryFullProcessImageName
    // is a direct Win32 API call against the process handle itself (no provider host round-trip),
    // resolves in practice immediately once the ETW start event fires, and - unlike
    // System.Diagnostics.Process.MainModule, which throws for a 32-bit process queried from this
    // 64-bit service - has no WOW64 cross-bitness restriction, since it doesn't walk the target's
    // module list the way MainModule does.
    // Two quick attempts, not one - a real regression hit on a real machine: the very first
    // (single-attempt, zero-delay) version of this method shipped, and a live default-deny test
    // (Rufus, elevated via UAC) went from "correctly blocked" (the older WMI-retry build) to
    // "nothing blocks at all" - worse than before this whole fix started. No exception was ever
    // logged for it (checked the Windows Event Log directly), meaning the call was cleanly
    // returning null/false rather than throwing - consistent with the very first ETW-adjacent
    // instant is sometimes too early even for this direct a call, not just for WMI. Logs the
    // Win32 error on failure now (previously silent) specifically so a repeat of this doesn't
    // have to be diagnosed by archaeology again.
    private string? GetProcessImagePathNative(int processId)
    {
        for (var attempt = 0; attempt < 2; attempt++)
        {
            if (attempt > 0) Thread.Sleep(30);
            var handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, processId);
            if (handle == IntPtr.Zero)
            {
                _logger.LogDebug("OpenProcess failed for PID {Pid}, Win32Error={Err}", processId, Marshal.GetLastWin32Error());
                continue;
            }
            try
            {
                var sb = new StringBuilder(1024);
                var size = (uint)sb.Capacity;
                if (QueryFullProcessImageName(handle, 0, sb, ref size))
                {
                    return sb.ToString(0, (int)size);
                }
                _logger.LogDebug("QueryFullProcessImageName failed for PID {Pid}, Win32Error={Err}", processId, Marshal.GetLastWin32Error());
            }
            finally
            {
                CloseHandle(handle);
            }
        }
        return null;
    }

    // Belt-and-suspenders fallback for when the native call above doesn't resolve a path (see its
    // doc comment) - the WMI-based approach the previous build shipped with, proven to correctly
    // block real installers in the same testing session the native-only version regressed on.
    // Slower than the native path (goes through the WinMgmt provider host), which is exactly why
    // it's the fallback and not the primary path, but default-deny falling back to "allow" should
    // never be the only outcome of the fast path not working out.
    //
    // Deliberately short now (was 60,100,150,200,250 = ~760ms) - live evidence showed a query
    // that fails on the first attempt essentially never succeeds on a later one either, because
    // the usual reason it fails is the process has already exited (common for short-lived helper
    // processes), not that WMI merely hasn't caught up yet. A long retry budget here doesn't
    // rescue those cases - it only ties up a thread pool worker for longer, for nothing. Now that
    // evaluation runs off the event-delivery thread (see OnProcessStarted()), a long budget here
    // can no longer cause the backlog collapse that motivated shortening it, but there's still no
    // reason to hold a worker open chasing a lookup that's overwhelmingly likely to keep failing.
    private static readonly int[] QueryRetryDelaysMs = [30, 60];

    private (string? path, string? commandLine) QueryProcessInfoViaWmi(int processId)
    {
        foreach (var delayMs in QueryRetryDelaysMs)
        {
            Thread.Sleep(delayMs);
            try
            {
                using var searcher = new ManagementObjectSearcher(
                    $"SELECT ExecutablePath, CommandLine FROM Win32_Process WHERE ProcessId = {processId}");
                foreach (ManagementObject mo in searcher.Get())
                {
                    var path = mo["ExecutablePath"] as string;
                    var commandLine = mo["CommandLine"] as string;
                    if (!string.IsNullOrEmpty(path))
                    {
                        return (path, commandLine);
                    }
                }
            }
            catch (Exception ex)
            {
                _logger.LogDebug(ex, "Could not query Win32_Process for PID {Pid}, will retry", processId);
            }
        }
        return (null, null);
    }

    private string? QueryCommandLine(int processId)
    {
        foreach (var delayMs in QueryRetryDelaysMs)
        {
            Thread.Sleep(delayMs);
            try
            {
                using var searcher = new ManagementObjectSearcher(
                    $"SELECT CommandLine FROM Win32_Process WHERE ProcessId = {processId}");
                foreach (ManagementObject mo in searcher.Get())
                {
                    var commandLine = mo["CommandLine"] as string;
                    if (!string.IsNullOrEmpty(commandLine))
                    {
                        return commandLine;
                    }
                }
            }
            catch (Exception ex)
            {
                _logger.LogDebug(ex, "Could not query Win32_Process for PID {Pid}, will retry", processId);
            }
        }
        return null;
    }

    // TEMPORARY diagnostic instrumentation - writes every evaluation decision to a plain-text
    // file so a live discrepancy (e.g. rules.enabled=true, service alive, but a known-untrusted
    // test exe still isn't blocked) can be root-caused directly instead of by inference. Remove
    // once the current investigation concludes.
    private readonly string _debugLogPath = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),
        "ITAssetSync", "ProcessControl", "debug.log");

    private void DebugLog(string message)
    {
        try
        {
            File.AppendAllText(_debugLogPath, $"{DateTime.Now:HH:mm:ss.fff} {message}{Environment.NewLine}");
        }
        catch { /* best effort */ }
    }

    // A real, severe bug hit on a real machine: with everything below still running inline on
    // this event handler, ManagementEventWatcher delivers events one at a time on a single
    // thread - so as soon as *any* one evaluation takes the multi-second retry path (see
    // GetProcessImagePathNative()/QueryProcessInfoViaWmi()'s comments), every process that starts
    // *during* that window queues up behind it. Each of those, once its delayed turn finally
    // comes, is now being evaluated against a PID that's very often already exited (common for
    // short-lived helper processes like `conhost.exe`/`csc.exe`/`cvtres.exe`), which also fails
    // and also burns the full retry budget - so the backlog never drains, it only grows. Directly
    // observed on a live debug log: the first few evaluations resolved a path in single-digit
    // milliseconds, then one evaluation fell into the slow path, and *every single one* after it
    // failed for the rest of the session, blocking default-deny for everything machine-wide, not
    // just the process that happened to trigger it. Fixed by making the event handler itself do
    // only the cheap, synchronous work (reading the event's own fields) and dispatching the
    // actual evaluation onto the thread pool - so a slow/failed lookup for one process can never
    // delay picking up the *next* process-start event.
    private void OnProcessStarted(object sender, EventArrivedEventArgs e)
    {
        int processId;
        int parentProcessId;
        string processName;
        try
        {
            processId = Convert.ToInt32(e.NewEvent["ProcessID"]);
            // Win32_ProcessStartTrace carries ParentProcessID directly on the event itself - no
            // extra WMI round-trip needed to get it, unlike the executable path/command line.
            parentProcessId = Convert.ToInt32(e.NewEvent["ParentProcessID"]);
            processName = e.NewEvent["ProcessName"]?.ToString() ?? "unknown";
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Error reading a process-start event");
            return;
        }
        _ = Task.Run(() => EvaluateAndEnforce(processId, parentProcessId, processName));
    }

    private void EvaluateAndEnforce(int processId, int parentProcessId, string processName)
    {
        try
        {
            var rules = LoadRules();
            DebugLog($"OnProcessStarted pid={processId} parentPid={parentProcessId} name={processName} enabled={rules?.Enabled}");
            if (rules is null || !rules.Enabled) return;

            // Path comes from a direct, immediate Win32 call - no WMI round-trip, so this
            // default-deny decision never races a fast-exiting/relaunching installer stub (see
            // GetProcessImagePathNative()'s doc comment). Evaluated on its own first so a
            // path-based block can kill right away, without waiting on the separate (and
            // inherently slower) WMI command-line lookup below at all.
            var path = GetProcessImagePathNative(processId);
            DebugLog($"  native path => {path ?? "NULL"}");
            string? commandLine = null;
            if (path is null)
            {
                // The native call didn't resolve a path at all - fall back to the WMI-based
                // lookup (see QueryProcessInfoViaWmi()'s doc comment) rather than treating this
                // as "nothing to check", which is exactly the failure mode that let real
                // installers through in two different builds already.
                (path, commandLine) = QueryProcessInfoViaWmi(processId);
                DebugLog($"  wmi fallback => path={path ?? "NULL"} cmd={commandLine ?? "NULL"}");
            }
            var (blocked, reason) = Evaluate(rules, path, commandLine);
            DebugLog($"  evaluate#1 => blocked={blocked} reason={reason} trustedFolders=[{string.Join(";", rules.TrustedFolders)}] hiddenTrustedFolders=[{string.Join(";", rules.HiddenTrustedFolders)}]");
            if (!blocked && commandLine is null)
            {
                // Not blocked by path alone and we don't have a command line yet - only now
                // worth the slower WMI lookup, to also catch command-pattern abuse (e.g. a
                // trusted cmd.exe/powershell.exe invoked with a malicious one-liner) that
                // path-based checks alone can't see.
                commandLine = QueryCommandLine(processId);
                (blocked, reason) = Evaluate(rules, path, commandLine);
                DebugLog($"  evaluate#2 => blocked={blocked} reason={reason}");
            }

            // Not blocked on its own merits, but its parent was itself killed as blocked within
            // the last few seconds - treat it as an extension of the same blocked launch. Closes
            // the gap a self-relaunching installer left open: the launcher stub gets evaluated and
            // killed correctly, but by then it may have already spawned its real installer as an
            // independent child process (its own PID, its own ETW start event) which - evaluated
            // purely on its own path/command-line - could look like ordinary work happening under
            // a trusted or temp-extraction folder and pass. A child born right after its parent
            // was blocked is treated as guilty by association rather than trusted by default.
            if (!blocked && IsRecentlyBlocked(parentProcessId))
            {
                blocked = true;
                reason = "parent-blocked";
                DebugLog($"  parent pid={parentProcessId} was recently blocked => treating child as blocked too");
            }

            if (!blocked) return;

            _recentlyBlockedPids[processId] = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
            PruneRecentlyBlocked();

            try
            {
                using var proc = Process.GetProcessById(processId);
                // Kills the whole process tree, not just this PID - a plain Kill() only ever
                // touched the single evaluated process, which was never enough on its own for a
                // launcher that already spawned a child by the time the kill landed (see the
                // parent-blocked check above; this is the same problem from the other direction -
                // catching children this process has *already* spawned by now, in addition to
                // ones it spawns after this point, which the check above catches independently).
                proc.Kill(entireProcessTree: true);
            }
            catch (Exception ex)
            {
                _logger.LogDebug(ex, "Could not terminate PID {Pid} (it may have already exited)", processId);
            }

            AppendEvent(new BlockedProcessEvent
            {
                ProcessName = processName,
                Path = path,
                CommandLine = commandLine,
                Reason = reason,
                Timestamp = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()
            });
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Error handling a process-start event");
            DebugLog($"  EXCEPTION: {ex}");
        }
    }

    private bool IsRecentlyBlocked(int pid)
    {
        if (!_recentlyBlockedPids.TryGetValue(pid, out var blockedAtMs)) return false;
        var ageMs = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() - blockedAtMs;
        return ageMs >= 0 && ageMs <= RecentlyBlockedWindow.TotalMilliseconds;
    }

    // Lazy cleanup (called only right after adding an entry, since that's the only time the
    // dictionary grows) rather than a background timer - keeps this simple for a dictionary that
    // only ever holds a handful of entries at once in practice.
    private void PruneRecentlyBlocked()
    {
        var cutoffMs = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() - (long)RecentlyBlockedWindow.TotalMilliseconds;
        foreach (var pid in _recentlyBlockedPids.Keys)
        {
            if (_recentlyBlockedPids.TryGetValue(pid, out var blockedAtMs) && blockedAtMs < cutoffMs)
            {
                _recentlyBlockedPids.TryRemove(pid, out _);
            }
        }
    }

    // Resolves both sides through Path.GetFullPath before comparing - defeats ".."-traversal
    // tricks (e.g. "C:\Program Files\App\..\..\Windows\Temp\x.exe") in addition to the existing
    // trailing-separator requirement below, which already stops a bare StartsWith bypass like
    // "C:\Program Files\AppFake\Malware.exe" matching a trusted "C:\Program Files\App" (the
    // required "\" right after "App" never appears in "AppFake").
    private static bool IsUnderTrustedPath(string path, IEnumerable<string> prefixes)
    {
        string fullPath;
        try
        {
            fullPath = Path.GetFullPath(path);
        }
        catch
        {
            return false;
        }

        foreach (var prefix in prefixes)
        {
            if (string.IsNullOrWhiteSpace(prefix)) continue;
            string fullPrefix;
            try
            {
                fullPrefix = Path.GetFullPath(prefix);
            }
            catch
            {
                continue;
            }

            if (string.Equals(fullPath, fullPrefix, StringComparison.OrdinalIgnoreCase) ||
                fullPath.StartsWith(fullPrefix.TrimEnd('\\') + "\\", StringComparison.OrdinalIgnoreCase))
            {
                return true;
            }
        }
        return false;
    }

    private static Dictionary<string, ApprovedComponent> BuildComponentsByPath(ProcessControlRules? rules)
    {
        var map = new Dictionary<string, ApprovedComponent>(StringComparer.OrdinalIgnoreCase);
        if (rules is null) return map;
        foreach (var component in rules.ApprovedComponents)
        {
            if (string.IsNullOrWhiteSpace(component.Path)) continue;
            try
            {
                map[Path.GetFullPath(component.Path)] = component;
            }
            catch
            {
                // Unparsable path - skip it rather than failing the whole rules load.
            }
        }
        return map;
    }

    private (bool blocked, string reason) Evaluate(ProcessControlRules rules, string? path, string? commandLine)
    {
        var nowMs = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();

        if (path is not null &&
            rules.TemporaryAllowlist.Any(a =>
                string.Equals(a.Path, path, StringComparison.OrdinalIgnoreCase) && nowMs < a.ExpiresAt))
        {
            return (false, "");
        }

        if (path is not null)
        {
            var ext = Path.GetExtension(path).ToLowerInvariant();
            if (rules.BlockedExtensions.Contains(ext))
            {
                // Default-deny: an .exe/.msi is blocked unless it lives under a trusted folder,
                // matches a manually admin-approved AllowedApplications entry (exact file path,
                // or a narrow install-folder prefix), or is one of the applications the dashboard
                // found already installed via the Windows uninstall registry the last time it
                // took a snapshot (ApprovedApplications - see shared/processControl.ts). Unlike
                // the old timestamp-based check this replaced, an executable that merely already
                // existed on disk (e.g. a downloaded-but-never-run installer) is NOT trusted just
                // because it predates protection being turned on - only applications Windows
                // itself considers actually installed are.
                var trustedFolder =
                    IsUnderTrustedPath(path, rules.TrustedFolders) ||
                    IsUnderTrustedPath(path, rules.HiddenTrustedFolders);
                var allowedApp = IsUnderTrustedPath(path, rules.AllowedApplications.Select(a => a.Path));
                var approvedApp = IsUnderTrustedPath(
                    path,
                    rules.ApprovedApplications
                        .Where(a => !string.IsNullOrWhiteSpace(a.InstallLocation))
                        .Select(a => a.InstallLocation!));

                if (!trustedFolder && !allowedApp && !approvedApp)
                {
                    return (true, "not-approved");
                }

                // Component-level tamper check: this exact path was fingerprinted when its
                // application was approved (see ApprovedComponent / applicationDb.ts). If the
                // live file's size or last-write-time no longer match what was recorded, treat
                // it as replaced - even though its containing folder is still trusted above.
                // Closes the gap folder-level trust alone leaves open (swapping an approved exe's
                // contents while keeping its name/path). A path with no tracked component (e.g.
                // discovery hasn't run for it yet, or was capped) is unaffected - this only adds
                // a check on top of the folder-level result, never replaces it.
                string canonicalPath;
                try
                {
                    canonicalPath = Path.GetFullPath(path);
                }
                catch
                {
                    canonicalPath = path;
                }
                if (_cachedComponentsByPath.TryGetValue(canonicalPath, out var component))
                {
                    try
                    {
                        var info = new FileInfo(path);
                        var liveMtimeMs = new DateTimeOffset(info.LastWriteTimeUtc, TimeSpan.Zero).ToUnixTimeMilliseconds();
                        if (info.Length != component.SizeBytes || liveMtimeMs != component.MtimeTicks)
                        {
                            return (true, "component-modified");
                        }
                    }
                    catch
                    {
                        // Can't stat it now (already gone/replaced mid-launch) - fail closed.
                        return (true, "component-modified");
                    }
                }
            }

            foreach (var filename in rules.BlockedFilenames)
            {
                if (!string.IsNullOrWhiteSpace(filename) &&
                    path.Contains(filename, StringComparison.OrdinalIgnoreCase))
                {
                    return (true, $"filename:{filename}");
                }
            }
        }

        if (commandLine is not null)
        {
            var lower = commandLine.ToLowerInvariant();
            foreach (var pattern in rules.CommandPatterns)
            {
                if (!string.IsNullOrWhiteSpace(pattern) && lower.Contains(pattern.ToLowerInvariant()))
                {
                    return (true, $"command:{pattern}");
                }
            }
        }

        return (false, "");
    }

    private ProcessControlRules? LoadRules()
    {
        try
        {
            if (!File.Exists(_rulesPath)) return null;

            // OnProcessStarted calls this for every process launch on the machine, not just ones
            // that end up blocked - re-parsing the whole file every time is wasted work the vast
            // majority of the time, since rules.json only actually changes when the dashboard
            // edits it. A cheap mtime stat lets the common case skip the read+parse entirely.
            var writeTimeUtc = File.GetLastWriteTimeUtc(_rulesPath);
            if (_cachedRules is not null && writeTimeUtc == _cachedRulesWriteTimeUtc)
            {
                return _cachedRules;
            }

            var json = File.ReadAllText(_rulesPath);
            var parsed = JsonSerializer.Deserialize<ProcessControlRules>(json, _jsonOptions);
            _cachedRules = parsed;
            _cachedRulesWriteTimeUtc = writeTimeUtc;
            _cachedComponentsByPath = BuildComponentsByPath(parsed);
            return parsed;
        }
        catch (Exception ex)
        {
            _logger.LogDebug(ex, "Could not read rules.json (may be mid-write)");
            return null;
        }
    }

    private void AppendEvent(BlockedProcessEvent evt)
    {
        try
        {
            var json = JsonSerializer.Serialize(evt, _jsonOptions);
            File.AppendAllText(_eventsPath, json + Environment.NewLine);
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Failed to write a blocked-process event");
        }
    }

    private void WriteHeartbeat(string state)
    {
        try
        {
            var heartbeat = new HeartbeatInfo
            {
                Pid = Environment.ProcessId,
                State = state,
                UpdatedAt = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()
            };
            File.WriteAllText(_heartbeatPath, JsonSerializer.Serialize(heartbeat, _jsonOptions));
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Failed to write heartbeat");
        }
    }
}
