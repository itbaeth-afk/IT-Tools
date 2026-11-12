using Microsoft.Extensions.Hosting.WindowsServices;
using ProcessControlService;

var builder = Host.CreateApplicationBuilder(args);
builder.Services.AddWindowsService(options =>
{
    options.ServiceName = "ITAssetSyncProcessControl";
});
builder.Services.AddHostedService<Worker>();
builder.Services.AddHostedService<UsbPolicyWorker>();
builder.Services.AddHostedService<SystemMonitorWorker>();
builder.Services.AddHostedService<RemoteSupportWorker>();

var host = builder.Build();
host.Run();
