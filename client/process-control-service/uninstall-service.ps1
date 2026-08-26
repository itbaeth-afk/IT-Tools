#Requires -RunAsAdministrator
# Dev/test helper only - counterpart to install-service.ps1.
Stop-Service ITAssetSyncProcessControl -Force -ErrorAction SilentlyContinue
sc.exe delete ITAssetSyncProcessControl
