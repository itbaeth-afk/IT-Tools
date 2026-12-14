using System.Diagnostics;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Text.Json;

namespace ProcessControlService;

public class RemoteConfigRequest
{
    public string Config { get; set; } = "";
    public string Signature { get; set; } = "";
}

public class RemoteConfig
{
    public string Host { get; set; } = "";
    public string Key { get; set; } = "";
    public string Password { get; set; } = "";
    public long Version { get; set; }
}

public class RemoteSupportStatus
{
    public bool RustDeskInstalled { get; set; }
    public string RustDeskId { get; set; } = "";
    public long AppliedVersion { get; set; }
    // rustdesk.exe's version/size/write time when a config was last applied. A RustDesk update or
    // reinstall can wipe its server/key/password settings, so a different value means re-apply.
    public string AppliedFingerprint { get; set; } = "";
    public string LastError { get; set; } = "";
    public long UpdatedAt { get; set; }
}

// Remote Support (RustDesk) - see platform/backend/app/remote_support.py. RustDesk only lets an
// elevated process change its server/key/password, so the dashboard (a normal user process)
// drops the server's signed `remote_config` frame into inbox\ and this LocalSystem service applies
// it. inbox\ is writable by every local user, so the signature (server-authenticity RSA key, the
// same pair the dashboard uses to verify the server) is what stops anyone from pointing RustDesk
// at their own server or password, and the version check stops an older signed config from being
// replayed. status.json (RustDesk ID, last result) is written outside inbox\, readable but not
// writable by users. The last applied signed request is kept in applied\ (SYSTEM + Administrators
// only, since it holds the permanent password) so the config can be re-applied after RustDesk is
// updated or reinstalled; it is re-verified every time it is loaded.
public class RemoteSupportWorker : BackgroundService
{
    private static readonly TimeSpan PollInterval = TimeSpan.FromSeconds(5);
    private static readonly TimeSpan IdRefreshInterval = TimeSpan.FromMinutes(5);
    private static readonly TimeSpan CommandTimeout = TimeSpan.FromSeconds(30);
    // The RustDesk installer hands the copy to a helper and keeps writing after it returns.
    private static readonly TimeSpan InstallSettleTime = TimeSpan.FromSeconds(45);
    private static readonly TimeSpan ReapplyRetryInterval = TimeSpan.FromMinutes(2);

    // Production server-authenticity public key - the same values as the dashboard's
    // serverAuth.ts and client/config.json. Public, not a secret. Overridable in appsettings.json
    // (admin-only, under Program Files) only so a test build can use a throwaway key pair (and
    // RemoteSupport:DataDir / RustDeskExe a scratch folder and a fake RustDesk).
    private const string DefaultModulusB64 =
        "xuOpLE2FBFtRY+Gtfpe7PPAJxM9oTNY9yYDV4ILA+U2oYEQpcK0jl0eDmnQ0HJIfy9Ruw880q2JL538kVyFNpfP/QtqjXBV/iBPPVqfPJ7rZxA5b1gC9AmDafXIsk1injN0FWPfiBf8hEkxt/XbyGApZROvNgmFywxr1nyiDljTkQDp1BK6eqp4tqL62YXnr+2RUvQdu6NhgjWH1YZ0v1TEvkKrw08ciB2ny2mZftEa3llBR3RSmDBh9GxyEGn3hbP3gTqmpgL49eLICoJ6rPVVwZ2GrEb0H0DEZlM9RfDtl/vZTX42lcERJhXT1U6Ue2TKI6llbdWzA7EzVpHKV0Q==";
    private const string DefaultExponentB64 = "AQAB";

    private readonly ILogger<RemoteSupportWorker> _logger;
    private readonly JsonSerializerOptions _jsonOptions = new(JsonSerializerOptions.Web);
    private readonly string _requestPath;
    private readonly string _statusPath;
    private readonly string _storedRequestPath;
    private readonly string _rustDeskExe;
    private readonly RSAParameters _publicKey;
    private RemoteSupportStatus _status;
    private DateTime _lastIdRefreshUtc = DateTime.MinValue;
    private string _seenFingerprint = "";
    private DateTime _seenFingerprintSinceUtc = DateTime.MinValue;
    private DateTime _lastReapplyAttemptUtc = DateTime.MinValue;

    public RemoteSupportWorker(ILogger<RemoteSupportWorker> logger, IConfiguration configuration)
    {
        _logger = logger;
        var dataDir = configuration["RemoteSupport:DataDir"] is { Length: > 0 } dir
            ? dir
            : Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),
                "ITAssetSync",
                "RemoteSupport");
        var inboxDir = Path.Combine(dataDir, "inbox");
        Directory.CreateDirectory(inboxDir);
        GrantAuthenticatedUsersModify(inboxDir);

        _requestPath = Path.Combine(inboxDir, "config-request.json");
        _statusPath = Path.Combine(dataDir, "status.json");
        var storeDir = Path.Combine(dataDir, "applied");
        PrepareAdminOnlyDir(storeDir);
        _storedRequestPath = Path.Combine(storeDir, "config-request.json");
        _rustDeskExe = configuration["RemoteSupport:RustDeskExe"] is { Length: > 0 } exe
            ? exe
            : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "RustDesk", "rustdesk.exe");
        _publicKey = new RSAParameters
        {
            Modulus = Convert.FromBase64String(configuration["RemoteSupport:ServerPublicKeyModulus"] is { Length: > 0 } m ? m : DefaultModulusB64),
            Exponent = Convert.FromBase64String(configuration["RemoteSupport:ServerPublicKeyExponent"] is { Length: > 0 } e ? e : DefaultExponentB64)
        };
        _status = LoadStatus();
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        while (!stoppingToken.IsCancellationRequested)
        {
            try
            {
                var installed = File.Exists(_rustDeskExe);
                if (installed != _status.RustDeskInstalled)
                {
                    _status.RustDeskInstalled = installed;
                    _lastIdRefreshUtc = DateTime.MinValue;
                    if (!installed) _status.RustDeskId = "";
                    SaveStatus();
                }
                if (installed && File.Exists(_requestPath)) ProcessRequest();
                if (installed) ReapplyIfRustDeskChanged();
                if (installed && DateTime.UtcNow - _lastIdRefreshUtc > IdRefreshInterval) RefreshId();
            }
            catch (Exception ex)
            {
                _logger.LogWarning(ex, "Remote Support cycle failed");
            }

            try
            {
                await Task.Delay(PollInterval, stoppingToken);
            }
            catch (TaskCanceledException)
            {
                // normal on shutdown
            }
        }
    }

    private void ProcessRequest()
    {
        RemoteConfigRequest? request;
        try
        {
            request = JsonSerializer.Deserialize<RemoteConfigRequest>(File.ReadAllText(_requestPath), _jsonOptions);
        }
        catch (Exception ex)
        {
            Fail($"unreadable request: {ex.Message}");
            return;
        }
        finally
        {
            TryDelete(_requestPath);
        }

        if (request is null || !VerifySignature(request.Config, request.Signature))
        {
            Fail("signature rejected");
            return;
        }

        RemoteConfig? config;
        try
        {
            config = JsonSerializer.Deserialize<RemoteConfig>(request.Config, _jsonOptions);
        }
        catch (Exception ex)
        {
            Fail($"invalid config: {ex.Message}");
            return;
        }
        if (config is null || config.Host == "" || config.Key == "" || config.Password == "")
        {
            Fail("incomplete config");
            return;
        }
        if (config.Version < _status.AppliedVersion)
        {
            return; // an older replay
        }
        var fingerprint = RustDeskFingerprint();
        if (config.Version == _status.AppliedVersion)
        {
            // Sent again on every reconnect. Keep a copy for re-applying later (machines set up
            // before applied\ existed have none yet), and apply it again only if RustDesk changed
            // since it was applied -- re-applying resets the server connection.
            StoreRequest(request);
            if (fingerprint == _status.AppliedFingerprint) return;
        }

        if (ApplyConfig(config, fingerprint))
        {
            StoreRequest(request);
            _logger.LogInformation("Remote Support config version {Version} applied", config.Version);
        }
    }

    private void ReapplyIfRustDeskChanged()
    {
        var fingerprint = RustDeskFingerprint();
        if (fingerprint == "" || fingerprint == _status.AppliedFingerprint) return;
        var now = DateTime.UtcNow;
        if (fingerprint != _seenFingerprint)
        {
            _seenFingerprint = fingerprint;
            _seenFingerprintSinceUtc = now;
            return;
        }
        if (now - _seenFingerprintSinceUtc < InstallSettleTime) return;
        if (now - _lastReapplyAttemptUtc < ReapplyRetryInterval) return;
        if (!File.Exists(_storedRequestPath)) return; // nothing applied yet; the server's frame will do it

        _lastReapplyAttemptUtc = now;
        RemoteConfigRequest? request = null;
        try
        {
            request = JsonSerializer.Deserialize<RemoteConfigRequest>(File.ReadAllText(_storedRequestPath), _jsonOptions);
        }
        catch
        {
            // treated as rejected below
        }
        RemoteConfig? config = null;
        if (request is not null && VerifySignature(request.Config, request.Signature))
        {
            try { config = JsonSerializer.Deserialize<RemoteConfig>(request.Config, _jsonOptions); } catch { }
        }
        if (config is null || config.Host == "" || config.Key == "" || config.Password == ""
            || config.Version != _status.AppliedVersion)
        {
            TryDelete(_storedRequestPath);
            Fail("stored config rejected");
            return;
        }
        if (ApplyConfig(config, fingerprint))
        {
            _logger.LogInformation("Remote Support config version {Version} re-applied after RustDesk changed", config.Version);
        }
    }

    private bool ApplyConfig(RemoteConfig config, string fingerprint)
    {
        // relay-server takes its own default port (21117), so drop the rendezvous port if one
        // was given ("host:21116").
        var relayHost = config.Host.Contains(':') ? config.Host[..config.Host.LastIndexOf(':')] : config.Host;
        var steps = new List<string[]>
        {
            new[] { "--option", "custom-rendezvous-server", config.Host },
            new[] { "--option", "relay-server", relayHost },
            new[] { "--option", "key", config.Key },
            // IT connects with the permanent password only; no one-time password, no click-to-accept.
            new[] { "--option", "verification-method", "use-permanent-password" },
            new[] { "--option", "approve-mode", "password" },
            new[] { "--password", config.Password }
        };
        foreach (var args in steps)
        {
            var (ok, output) = RunRustDesk(args);
            if (!ok)
            {
                // Never log the password argument itself.
                Fail($"{args[0]} {(args[0] == "--password" ? "" : args[1])} failed: {output}".Trim());
                return false;
            }
        }

        _status.AppliedVersion = config.Version;
        _status.AppliedFingerprint = fingerprint;
        _status.LastError = "";
        _lastIdRefreshUtc = DateTime.MinValue; // the ID can change once the new server registers it
        SaveStatus();
        return true;
    }

    private string RustDeskFingerprint()
    {
        try
        {
            var file = new FileInfo(_rustDeskExe);
            if (!file.Exists) return "";
            var version = FileVersionInfo.GetVersionInfo(_rustDeskExe).ProductVersion ?? "";
            return $"{version}|{file.Length}|{file.LastWriteTimeUtc.Ticks}";
        }
        catch
        {
            return ""; // locked mid-install; checked again next cycle
        }
    }

    private void StoreRequest(RemoteConfigRequest request)
    {
        try
        {
            var json = JsonSerializer.Serialize(request, _jsonOptions);
            if (File.Exists(_storedRequestPath) && File.ReadAllText(_storedRequestPath) == json) return;
            var tmp = _storedRequestPath + ".tmp";
            TryDelete(tmp); // a fresh file inherits the folder's admin-only ACL
            File.WriteAllText(tmp, json);
            File.Move(tmp, _storedRequestPath, overwrite: true);
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Failed to keep the applied Remote Support config");
        }
    }

    private bool VerifySignature(string config, string signatureB64)
    {
        if (string.IsNullOrEmpty(config) || string.IsNullOrEmpty(signatureB64)) return false;
        try
        {
            using var rsa = RSA.Create();
            rsa.ImportParameters(_publicKey);
            return rsa.VerifyData(Encoding.UTF8.GetBytes(config), Convert.FromBase64String(signatureB64),
                HashAlgorithmName.SHA256, RSASignaturePadding.Pkcs1);
        }
        catch
        {
            return false;
        }
    }

    private void RefreshId()
    {
        _lastIdRefreshUtc = DateTime.UtcNow;
        var (ok, output) = RunRustDesk(new[] { "--get-id" });
        var id = ok ? output.Trim() : "";
        if (id.Length > 0 && id.Length <= 50 && id.All(c => char.IsLetterOrDigit(c) || c is '-' or '_' or '.')
            && id != _status.RustDeskId)
        {
            _status.RustDeskId = id;
            SaveStatus();
        }
    }

    private (bool ok, string output) RunRustDesk(string[] args)
    {
        try
        {
            var psi = new ProcessStartInfo(_rustDeskExe)
            {
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true
            };
            foreach (var arg in args) psi.ArgumentList.Add(arg);
            using var process = Process.Start(psi);
            if (process is null) return (false, "could not start");
            var stdout = process.StandardOutput.ReadToEndAsync();
            if (!process.WaitForExit(CommandTimeout))
            {
                try { process.Kill(entireProcessTree: true); } catch { }
                return (false, "timed out");
            }
            var output = stdout.Wait(TimeSpan.FromSeconds(2)) ? stdout.Result : "";
            // RustDesk prints these instead of failing with an exit code.
            if (output.Contains("privileges required", StringComparison.OrdinalIgnoreCase) ||
                output.Contains("disabled", StringComparison.OrdinalIgnoreCase))
            {
                return (false, output.Trim());
            }
            return (true, output);
        }
        catch (Exception ex)
        {
            return (false, ex.Message);
        }
    }

    private void Fail(string error)
    {
        _logger.LogWarning("Remote Support config not applied: {Error}", error);
        _status.LastError = error;
        SaveStatus();
    }

    private RemoteSupportStatus LoadStatus()
    {
        try
        {
            if (File.Exists(_statusPath))
            {
                return JsonSerializer.Deserialize<RemoteSupportStatus>(File.ReadAllText(_statusPath), _jsonOptions)
                       ?? new RemoteSupportStatus();
            }
        }
        catch
        {
            // Corrupt status only costs a re-apply of the next config.
        }
        return new RemoteSupportStatus();
    }

    private void SaveStatus()
    {
        try
        {
            _status.UpdatedAt = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds();
            var tmp = _statusPath + ".tmp";
            File.WriteAllText(tmp, JsonSerializer.Serialize(_status, _jsonOptions));
            File.Move(tmp, _statusPath, overwrite: true);
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Failed to write Remote Support status");
        }
    }

    private static void TryDelete(string path)
    {
        try { File.Delete(path); } catch { }
    }

    // Users can create folders under ProgramData, so this folder (and files in it) may have been
    // made in advance with extra access entries. The whole DACL is replaced -- icacls /grant:r would
    // keep someone else's explicit entry -- then any file already inside is recreated so it carries
    // only the folder's inherited ACL (an explicit entry or a hard link would otherwise survive).
    private void PrepareAdminOnlyDir(string dir)
    {
        try
        {
            if (Directory.Exists(dir) && new DirectoryInfo(dir).Attributes.HasFlag(FileAttributes.ReparsePoint))
            {
                Directory.Delete(dir);
            }
            Directory.CreateDirectory(dir);
            var security = new DirectorySecurity();
            security.SetAccessRuleProtection(isProtected: true, preserveInheritance: false);
            foreach (var sid in new[] { WellKnownSidType.LocalSystemSid, WellKnownSidType.BuiltinAdministratorsSid })
            {
                security.AddAccessRule(new FileSystemAccessRule(
                    new SecurityIdentifier(sid, null), FileSystemRights.FullControl,
                    InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit,
                    PropagationFlags.None, AccessControlType.Allow));
            }
            new DirectoryInfo(dir).SetAccessControl(security);
            RunIcacls(dir, "/setowner", "*S-1-5-32-544", "/T", "/C");

            foreach (var entry in Directory.EnumerateFileSystemEntries(dir))
            {
                if (Path.GetFileName(entry) == "config-request.json" && File.Exists(entry)
                    && !File.GetAttributes(entry).HasFlag(FileAttributes.ReparsePoint))
                {
                    var text = File.ReadAllText(entry);
                    File.Delete(entry);
                    File.WriteAllText(entry, text);
                }
                else if (Directory.Exists(entry))
                {
                    Directory.Delete(entry, recursive: true);
                }
                else
                {
                    File.Delete(entry);
                }
            }
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Could not restrict {Dir}", dir);
        }
    }

    private static void RunIcacls(params string[] args)
    {
        var psi = new ProcessStartInfo("icacls.exe")
        {
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true
        };
        foreach (var arg in args) psi.ArgumentList.Add(arg);
        using var process = Process.Start(psi);
        process?.WaitForExit(5000);
    }

    private void GrantAuthenticatedUsersModify(string dir)
    {
        // *S-1-5-11 = Authenticated Users (raw SID, so non-English Windows works too).
        try
        {
            var psi = new ProcessStartInfo("icacls.exe")
            {
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true
            };
            psi.ArgumentList.Add(dir);
            psi.ArgumentList.Add("/grant");
            psi.ArgumentList.Add("*S-1-5-11:(OI)(CI)M");
            using var process = Process.Start(psi);
            process?.WaitForExit(5000);
        }
        catch (Exception ex)
        {
            _logger.LogWarning(ex, "Could not grant Authenticated Users access to {Dir}", dir);
        }
    }
}
