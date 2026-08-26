namespace ProcessControlService;

public class TemporaryAllowlistEntry
{
    public string Path { get; set; } = "";
    public long ExpiresAt { get; set; }
}

// A single admin-added application, allowed by exact file path or by its install folder (same
// prefix-match rule as TrustedFolders) - unconditionally trusted, independent of
// ApprovedApplications. Kept as a manual escape hatch for whatever the registry-based snapshot
// misses, most notably a portable app with no Windows uninstall registry entry at all.
public class AllowedApplication
{
    public string Id { get; set; } = "";
    public string Label { get; set; } = "";
    public string Path { get; set; } = "";
    public long AddedAt { get; set; }
}

// One entry per application the dashboard found already installed (via the Windows uninstall
// registry) the last time it took a snapshot - see shared/processControl.ts's ApprovedApplication
// for the full reasoning. Worker.cs only ever reads InstallLocation; the rest rides along in the
// JSON purely because the dashboard owns this list's shape and there's no reason to strip it here.
public class ApprovedApplication
{
    public string Id { get; set; } = "";
    public string Name { get; set; } = "";
    public string? Version { get; set; }
    public string? Publisher { get; set; }
    public string? InstallLocation { get; set; }
    public string Source { get; set; } = "registry";
    public long DiscoveredAt { get; set; }
    public string Status { get; set; } = "approved";
}

// One discovered .exe belonging to an approved application's install folder, fingerprinted by
// the dashboard (see shared/processControl.ts's ApprovedComponent / applicationDb.ts) - lets
// Evaluate() additionally block a file whose size/mtime changed since it was approved, even
// though its containing folder is still trusted (closes the "swap an approved exe for something
// else at the same path" gap folder-level trust alone leaves open). Despite the name, MtimeTicks
// is Unix-epoch *milliseconds* (matching Node's fs.Stats.mtimeMs, floored - see
// processControlService.ts), not .NET DateTime ticks - named to match the JSON field the
// dashboard already writes, not renamed for a superficial C# naming convention.
public class ApprovedComponent
{
    public string Path { get; set; } = "";
    public long SizeBytes { get; set; }
    public long MtimeTicks { get; set; }
}

public class ProcessControlRules
{
    public bool Enabled { get; set; }
    public List<string> BlockedExtensions { get; set; } = new();
    public List<string> TrustedFolders { get; set; } = new();
    // Written by processControlService.ts's persistRules(), deliberately never exposed through
    // the dashboard's own admin-editable trustedFolders list (see that field's doc comment there)
    // - the collector's own install folder and C:\Windows, so neither can be removed via the
    // rule editor's UI. Checked identically to TrustedFolders in Evaluate(), just a separate list.
    public List<string> HiddenTrustedFolders { get; set; } = new();
    public List<AllowedApplication> AllowedApplications { get; set; } = new();
    // Snapshot of applications the Windows uninstall registry reports as already installed as of
    // the last enable()/resume - see Worker.cs's Evaluate() for the actual check and
    // shared/processControl.ts's ApprovedApplication for the full reasoning. This, not a
    // timestamp, is what "already installed before protection was turned on" means now.
    public List<ApprovedApplication> ApprovedApplications { get; set; } = new();
    // Per-file fingerprints for executables discovered inside ApprovedApplications' install
    // folders - see ApprovedComponent.
    public List<ApprovedComponent> ApprovedComponents { get; set; } = new();
    public List<string> BlockedFilenames { get; set; } = new();
    public List<string> CommandPatterns { get; set; } = new();
    public List<TemporaryAllowlistEntry> TemporaryAllowlist { get; set; } = new();
}

public class BlockedProcessEvent
{
    public string ProcessName { get; set; } = "";
    public string? Path { get; set; }
    public string? CommandLine { get; set; }
    public string Reason { get; set; } = "";
    public long Timestamp { get; set; }
}

public class HeartbeatInfo
{
    public int Pid { get; set; }
    public string State { get; set; } = "active";
    public long UpdatedAt { get; set; }
}
