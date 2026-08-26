using System.Net.NetworkInformation;
using System.Text.Json;
using Microsoft.Win32;

namespace ProcessControlService;

public class SystemMonitorEvent
{
    public string Subtype { get; set; } = "";
    public long Timestamp { get; set; }
}

// Suspend/resume and network-availability broadcasts are machine-wide, so these fire correctly
// even though this service runs in Session 0 (isolated from the interactive desktop) - unlike
// foreground-window tracking, which genuinely needs interactive-desktop access this service
// does not have, so app/web usage tracking deliberately stays in the Electron dashboard for now.
// Lock-screen/unlock-screen detection was considered here too (SystemEvents.SessionSwitch) but
// WTSRegisterSessionNotification needs the NOTIFY_FOR_ALL_SESSIONS flag to see another
// session's lock state from a Session-0 service, and it's unverified whether SystemEvents sets
// that flag internally - left in Electron's powerMonitor instead rather than guess.
public class SystemMonitorWorker : BackgroundService
{
    private readonly ILogger<SystemMonitorWorker> _logger;
    private readonly string _eventsPath;
    private readonly JsonSerializerOptions _jsonOptions = new(JsonSerializerOptions.Web);
    private bool _networkOnline;

    public SystemMonitorWorker(ILogger<SystemMonitorWorker> logger)
    {
        _logger = logger;
        var dataDir = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),
            "ITAssetSync",
            "Monitoring");
        Directory.CreateDirectory(dataDir);
        _eventsPath = Path.Combine(dataDir, "events.jsonl");
        _networkOnline = NetworkInterface.GetIsNetworkAvailable();
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        SystemEvents.PowerModeChanged += OnPowerModeChanged;
        NetworkChange.NetworkAvailabilityChanged += OnNetworkAvailabilityChanged;

        try
        {
            await Task.Delay(Timeout.Infinite, stoppingToken);
        }
        catch (TaskCanceledException)
        {
            // normal on shutdown
        }
        finally
        {
            SystemEvents.PowerModeChanged -= OnPowerModeChanged;
            NetworkChange.NetworkAvailabilityChanged -= OnNetworkAvailabilityChanged;
        }
    }

    private void OnPowerModeChanged(object? sender, PowerModeChangedEventArgs e)
    {
        if (e.Mode == PowerModes.Suspend) AppendEvent("suspend");
        else if (e.Mode == PowerModes.Resume) AppendEvent("resume");
    }

    private void OnNetworkAvailabilityChanged(object? sender, NetworkAvailabilityEventArgs e)
    {
        if (e.IsAvailable == _networkOnline) return;
        _networkOnline = e.IsAvailable;
        AppendEvent(e.IsAvailable ? "network-online" : "network-offline");
    }

    private void AppendEvent(string subtype)
    {
        try
        {
            var evt = new SystemMonitorEvent { Subtype = subtype, Timestamp = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() };
            File.AppendAllText(_eventsPath, JsonSerializer.Serialize(evt, _jsonOptions) + Environment.NewLine);
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Failed to write a system monitor event");
        }
    }
}
