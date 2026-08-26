using Microsoft.Win32;
using System.Linq;
using System.Text.Json;

namespace ProcessControlService;

public class UsbControlRules
{
    public string Mode { get; set; } = "allow";
    public List<UsbWhitelistEntry> Whitelist { get; set; } = new();
}

public class UsbWhitelistEntry
{
    public string HardwareId { get; set; } = "";
    public string Label { get; set; } = "";
}

// "Removable Disks" policy class - the same registry area Local Group Policy Editor's
// Computer Configuration > Administrative Templates > System > Removable Storage Access
// writes to. Deliberately scoped to this specific, Microsoft-documented class rather than a
// broader device-class deny: this class only covers media Windows flags as removable, so it
// cannot affect fixed internal drives. Re-applied every poll cycle (rather than diffed) so an
// external registry edit trying to undo the policy gets reverted within one cycle.
public class UsbPolicyWorker : BackgroundService
{
    private const string PolicyKeyPath =
        @"SOFTWARE\Policies\Microsoft\Windows\RemovableStorageDevices\{53f56307-b6bf-11d0-94f2-00a0c91efb8b}";
    private const string DeviceInstallPolicyPath = @"SOFTWARE\Policies\Microsoft\Windows\DeviceInstall\Restrictions";
    private const string UsbStorageCompatibleId = "USBSTOR\\Disk";

    private readonly ILogger<UsbPolicyWorker> _logger;
    private readonly string _policyPath;
    private readonly string _heartbeatPath;
    private readonly JsonSerializerOptions _jsonOptions = new(JsonSerializerOptions.Web);
    private bool _failureLogged;

    public UsbPolicyWorker(ILogger<UsbPolicyWorker> logger)
    {
        _logger = logger;
        var dataDir = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),
            "ITAssetSync",
            "UsbControl");
        Directory.CreateDirectory(dataDir);
        _policyPath = Path.Combine(dataDir, "policy.json");
        _heartbeatPath = Path.Combine(dataDir, "heartbeat.json");
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        while (!stoppingToken.IsCancellationRequested)
        {
            var state = "active";
            try
            {
                var rules = LoadRules();
                ApplyPolicy(rules);
                _failureLogged = false;
            }
            catch (Exception ex)
            {
                if (!_failureLogged)
                {
                    _logger.LogError(ex, "Failed to apply USB policy (needs Administrator/SYSTEM rights). Will keep retrying.");
                    _failureLogged = true;
                }
                state = "failed";
            }

            WriteHeartbeat(state);
            try
            {
                await Task.Delay(TimeSpan.FromSeconds(5), stoppingToken);
            }
            catch (TaskCanceledException)
            {
                // normal on shutdown
            }
        }
    }

    private UsbControlRules LoadRules()
    {
        if (!File.Exists(_policyPath)) return new UsbControlRules();
        var json = File.ReadAllText(_policyPath);
        return JsonSerializer.Deserialize<UsbControlRules>(json, _jsonOptions) ?? new UsbControlRules();
    }

    private void ApplyPolicy(UsbControlRules rules)
    {
        using var removableKey = Registry.LocalMachine.CreateSubKey(PolicyKeyPath)
            ?? throw new InvalidOperationException("Could not open/create the Removable Storage Access policy key.");
        using var deviceInstallKey = Registry.LocalMachine.CreateSubKey(DeviceInstallPolicyPath)
            ?? throw new InvalidOperationException("Could not open/create the Device Installation Restrictions policy key.");

        switch (rules.Mode)
        {
            case "block":
                removableKey.SetValue("Deny_Read", 1, RegistryValueKind.DWord);
                removableKey.SetValue("Deny_Write", 1, RegistryValueKind.DWord);
                ClearDeviceInstallRestrictions(deviceInstallKey);
                break;
            case "read-only":
                removableKey.DeleteValue("Deny_Read", throwOnMissingValue: false);
                removableKey.SetValue("Deny_Write", 1, RegistryValueKind.DWord);
                ClearDeviceInstallRestrictions(deviceInstallKey);
                break;
            case "whitelist":
                ClearRemovableStorageDeny(removableKey);
                ApplyWhitelist(deviceInstallKey, rules.Whitelist);
                break;
            case "allow":
            default:
                ClearRemovableStorageDeny(removableKey);
                ClearDeviceInstallRestrictions(deviceInstallKey);
                break;
        }
    }

    // Denies the generic "USBSTOR\Disk" compatible ID - shared by every USB mass-storage
    // device's ID list - rather than the DiskDrive setup class. Internal SATA/NVMe drives are
    // never enumerated under USBSTOR, so this cannot deny installation of the machine's own
    // boot drive the way a class-wide deny could. AllowDeviceIDs entries take precedence over
    // DenyDeviceIDs matches for the same device per Windows' documented policy precedence, so
    // whitelisted drives keep working even though their compatible ID also matches the deny.
    private static void ApplyWhitelist(RegistryKey deviceInstallKey, List<UsbWhitelistEntry> whitelist)
    {
        deviceInstallKey.SetValue("DenyDeviceIDs", new[] { UsbStorageCompatibleId }, RegistryValueKind.MultiString);
        deviceInstallKey.SetValue("DenyDeviceIDsRetroactive", 1, RegistryValueKind.DWord);

        var allowed = whitelist
            .Select(w => w.HardwareId)
            .Where(id => !string.IsNullOrWhiteSpace(id))
            .Distinct()
            .ToArray();

        if (allowed.Length > 0)
        {
            deviceInstallKey.SetValue("AllowDeviceIDs", allowed, RegistryValueKind.MultiString);
            deviceInstallKey.SetValue("AllowDeviceIDsRetroactive", 1, RegistryValueKind.DWord);
        }
        else
        {
            deviceInstallKey.DeleteValue("AllowDeviceIDs", throwOnMissingValue: false);
            deviceInstallKey.DeleteValue("AllowDeviceIDsRetroactive", throwOnMissingValue: false);
        }
    }

    private static void ClearRemovableStorageDeny(RegistryKey key)
    {
        key.DeleteValue("Deny_Read", throwOnMissingValue: false);
        key.DeleteValue("Deny_Write", throwOnMissingValue: false);
    }

    private static void ClearDeviceInstallRestrictions(RegistryKey key)
    {
        key.DeleteValue("DenyDeviceIDs", throwOnMissingValue: false);
        key.DeleteValue("DenyDeviceIDsRetroactive", throwOnMissingValue: false);
        key.DeleteValue("AllowDeviceIDs", throwOnMissingValue: false);
        key.DeleteValue("AllowDeviceIDsRetroactive", throwOnMissingValue: false);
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
            _logger.LogWarning(ex, "Failed to write USB policy heartbeat");
        }
    }
}
