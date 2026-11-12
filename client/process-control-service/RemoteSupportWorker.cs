using System.Diagnostics;
using System.Security.Cryptography;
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
// writable by users.
public class RemoteSupportWorker : BackgroundService
{
    private static readonly TimeSpan PollInterval = TimeSpan.FromSeconds(5);
    private static readonly TimeSpan IdRefreshInterval = TimeSpan.FromMinutes(5);
    private static readonly TimeSpan CommandTimeout = TimeSpan.FromSeconds(30);

    // Production server-authenticity public key - the same values as the dashboard's
    // serverAuth.ts and client/config.json. Public, not a secret. Overridable in appsettings.json
    // (admin-only, under Program Files) only so a test build can use a throwaway key pair.
    private const string DefaultModulusB64 =
        "xuOpLE2FBFtRY+Gtfpe7PPAJxM9oTNY9yYDV4ILA+U2oYEQpcK0jl0eDmnQ0HJIfy9Ruw880q2JL538kVyFNpfP/QtqjXBV/iBPPVqfPJ7rZxA5b1gC9AmDafXIsk1injN0FWPfiBf8hEkxt/XbyGApZROvNgmFywxr1nyiDljTkQDp1BK6eqp4tqL62YXnr+2RUvQdu6NhgjWH1YZ0v1TEvkKrw08ciB2ny2mZftEa3llBR3RSmDBh9GxyEGn3hbP3gTqmpgL49eLICoJ6rPVVwZ2GrEb0H0DEZlM9RfDtl/vZTX42lcERJhXT1U6Ue2TKI6llbdWzA7EzVpHKV0Q==";
    private const string DefaultExponentB64 = "AQAB";

    private readonly ILogger<RemoteSupportWorker> _logger;
    private readonly JsonSerializerOptions _jsonOptions = new(JsonSerializerOptions.Web);
    private readonly string _requestPath;
    private readonly string _statusPath;
    private readonly string _rustDeskExe;
    private readonly RSAParameters _publicKey;
    private RemoteSupportStatus _status;
    private DateTime _lastIdRefreshUtc = DateTime.MinValue;

    public RemoteSupportWorker(ILogger<RemoteSupportWorker> logger, IConfiguration configuration)
    {
        _logger = logger;
        var dataDir = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),
            "ITAssetSync",
            "RemoteSupport");
        var inboxDir = Path.Combine(dataDir, "inbox");
        Directory.CreateDirectory(inboxDir);
        GrantAuthenticatedUsersModify(inboxDir);

        _requestPath = Path.Combine(inboxDir, "config-request.json");
        _statusPath = Path.Combine(dataDir, "status.json");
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
        if (config.Version <= _status.AppliedVersion)
        {
            return; // already applied (sent again on every reconnect) or an older replay
        }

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
                return;
            }
        }

        _status.AppliedVersion = config.Version;
        _status.LastError = "";
        _lastIdRefreshUtc = DateTime.MinValue; // the ID can change once the new server registers it
        SaveStatus();
        _logger.LogInformation("Remote Support config version {Version} applied", config.Version);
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
