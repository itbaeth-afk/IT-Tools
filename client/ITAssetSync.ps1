# IT Asset Sync - Combined Client
# Single-window app: shows PC info, lets user fill in extras, submits to the IT backend.

# Bump this on every change that ships in a new build -- shown in both the
# main window's and the Windows Config dialog's title bar + a small status
# bar label, specifically so a rebuilt .exe can be told apart from a stale
# one at a glance during support/bug reports, instead of guessing from
# build timestamps.
$script:APP_VERSION = '5.0'

[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName Microsoft.VisualBasic
# WPF -- used for the redesigned dialogs (Server Setup / Login / Restart /
# Logout prompts so far; more windows migrate over time, see CLAUDE.md "UI
# redesign"). Coexists fine with System.Windows.Forms on the same STA
# thread -- both are shown modally via their own ShowDialog(), never
# nested/embedded in each other, so there's no message-loop conflict.
Add-Type -AssemblyName PresentationFramework
Add-Type -AssemblyName PresentationCore
Add-Type -AssemblyName WindowsBase

# === WPF design system (flat blue/white, shared across every WPF-based dialog) ==
# One shared XAML fragment (colors + Styles + ControlTemplates), textually
# spliced into each window's own <Window.Resources> at parse time via
# New-DesignedWindow below -- StaticResource lookups resolve during
# [Windows.Markup.XamlReader]::Parse() itself, so the fragment must already
# be present in the text BEFORE parsing, not attached afterward (a
# Resources.MergedDictionaries.Add() done post-parse would be too late for
# any StaticResource reference and would need DynamicResource everywhere
# instead -- simpler to just splice the text in once, here). Kept as one
# constant so a future palette/style change only needs editing in this one
# place to reach every WPF window built after this line.
$script:WpfDesignSystemXaml = @'
<SolidColorBrush x:Key="Brush.Background" Color="#F5F7FA"/>
<SolidColorBrush x:Key="Brush.Card" Color="#FFFFFF"/>
<SolidColorBrush x:Key="Brush.Border" Color="#E2E5EA"/>
<SolidColorBrush x:Key="Brush.Primary" Color="#0B5FFF"/>
<SolidColorBrush x:Key="Brush.PrimaryHover" Color="#0A52D9"/>
<SolidColorBrush x:Key="Brush.TextPrimary" Color="#1F2430"/>
<SolidColorBrush x:Key="Brush.TextSecondary" Color="#6B7280"/>
<SolidColorBrush x:Key="Brush.Danger" Color="#DC2626"/>
<SolidColorBrush x:Key="Brush.Success" Color="#16A34A"/>

<Style x:Key="Text.Title" TargetType="TextBlock">
    <Setter Property="FontFamily" Value="Segoe UI"/>
    <Setter Property="FontSize" Value="20"/>
    <Setter Property="FontWeight" Value="SemiBold"/>
    <Setter Property="Foreground" Value="{StaticResource Brush.TextPrimary}"/>
    <Setter Property="TextWrapping" Value="Wrap"/>
</Style>
<Style x:Key="Text.Section" TargetType="TextBlock">
    <Setter Property="FontFamily" Value="Segoe UI"/>
    <Setter Property="FontSize" Value="14"/>
    <Setter Property="FontWeight" Value="SemiBold"/>
    <Setter Property="Foreground" Value="{StaticResource Brush.Primary}"/>
</Style>
<Style x:Key="Text.Body" TargetType="TextBlock">
    <Setter Property="FontFamily" Value="Segoe UI"/>
    <Setter Property="FontSize" Value="13"/>
    <Setter Property="Foreground" Value="{StaticResource Brush.TextPrimary}"/>
    <Setter Property="TextWrapping" Value="Wrap"/>
</Style>
<Style x:Key="Text.Label" TargetType="TextBlock">
    <Setter Property="FontFamily" Value="Segoe UI"/>
    <Setter Property="FontSize" Value="13"/>
    <Setter Property="Foreground" Value="{StaticResource Brush.TextPrimary}"/>
</Style>
<Style x:Key="Text.Caption" TargetType="TextBlock">
    <Setter Property="FontFamily" Value="Segoe UI"/>
    <Setter Property="FontSize" Value="11"/>
    <Setter Property="Foreground" Value="{StaticResource Brush.TextSecondary}"/>
    <Setter Property="TextWrapping" Value="Wrap"/>
</Style>
<Style x:Key="Text.Status" TargetType="TextBlock">
    <Setter Property="FontFamily" Value="Segoe UI"/>
    <Setter Property="FontSize" Value="12"/>
    <Setter Property="TextWrapping" Value="Wrap"/>
    <Setter Property="Foreground" Value="{StaticResource Brush.TextSecondary}"/>
</Style>

<!-- TextBox / PasswordBox share the same rounded, focus-highlighted look.
     Two separate Styles (not one shared via BasedOn+TargetType="Control")
     because each needs its own ControlTemplate wired to its own real
     content-host part name (PART_ContentHost on both, but kept distinct
     per control type for clarity and to avoid TemplateBinding ambiguity). -->
<Style x:Key="Input.TextBox" TargetType="TextBox">
    <Setter Property="FontFamily" Value="Segoe UI"/>
    <Setter Property="FontSize" Value="13"/>
    <Setter Property="Padding" Value="10,7"/>
    <Setter Property="BorderBrush" Value="{StaticResource Brush.Border}"/>
    <Setter Property="BorderThickness" Value="1"/>
    <Setter Property="Background" Value="White"/>
    <!-- Explicit, not inherited: Foreground is an inherited property; with
         no Setter here it would otherwise resolve through ambient/system
         defaults, which on a Windows machine set to Dark mode resolves to
         a light/white text color. Combined with this control's hardcoded
         White Background above, that's invisible white-on-white typed
         text; confirmed as a real production bug (login/server-setup
         fields unreadable while typing on a dark-mode machine). -->
    <Setter Property="Foreground" Value="{StaticResource Brush.TextPrimary}"/>
    <!-- MinHeight, not Height: confirmed by isolated testing that a plain
         Height Setter combined with a Padding Setter, on a Style that also
         supplies a custom Template referencing {TemplateBinding Padding},
         makes the internal TextBoxView render typed text at a tiny,
         near-illegible scale clipped in the corner: a real, reproducible
         WPF layout bug (not just a hypothesis), independent of the
         Foreground fix above. Removing either the Height Setter or the
         Padding Setter alone made it go away; swapping Height for MinHeight
         fixes it while still keeping the box a consistent ~36px tall in
         practice. Don't change this back to Height="36" without re-testing
         real typed input (not just checking the .Foreground property
         value, which stays correct either way and does not reveal this
         bug on its own). -->
    <Setter Property="MinHeight" Value="36"/>
    <Setter Property="Template">
        <Setter.Value>
            <ControlTemplate TargetType="TextBox">
                <Border x:Name="border" CornerRadius="6" Background="{TemplateBinding Background}"
                        BorderBrush="{TemplateBinding BorderBrush}" BorderThickness="{TemplateBinding BorderThickness}">
                    <ScrollViewer x:Name="PART_ContentHost" Margin="{TemplateBinding Padding}" VerticalAlignment="Center"/>
                </Border>
                <ControlTemplate.Triggers>
                    <Trigger Property="IsKeyboardFocusWithin" Value="True">
                        <Setter TargetName="border" Property="BorderBrush" Value="{StaticResource Brush.Primary}"/>
                        <Setter TargetName="border" Property="BorderThickness" Value="2"/>
                    </Trigger>
                </ControlTemplate.Triggers>
            </ControlTemplate>
        </Setter.Value>
    </Setter>
</Style>
<Style x:Key="Input.PasswordBox" TargetType="PasswordBox">
    <Setter Property="FontFamily" Value="Segoe UI"/>
    <Setter Property="FontSize" Value="13"/>
    <Setter Property="Padding" Value="10,7"/>
    <Setter Property="BorderBrush" Value="{StaticResource Brush.Border}"/>
    <Setter Property="BorderThickness" Value="1"/>
    <Setter Property="Background" Value="White"/>
    <!-- Same dark-mode-invisible-text fix as Input.TextBox above; the
         masked dots render in this color too. -->
    <Setter Property="Foreground" Value="{StaticResource Brush.TextPrimary}"/>
    <!-- Same MinHeight-not-Height fix as Input.TextBox above. -->
    <Setter Property="MinHeight" Value="36"/>
    <Setter Property="Template">
        <Setter.Value>
            <ControlTemplate TargetType="PasswordBox">
                <Border x:Name="border" CornerRadius="6" Background="{TemplateBinding Background}"
                        BorderBrush="{TemplateBinding BorderBrush}" BorderThickness="{TemplateBinding BorderThickness}">
                    <ScrollViewer x:Name="PART_ContentHost" Margin="{TemplateBinding Padding}" VerticalAlignment="Center"/>
                </Border>
                <ControlTemplate.Triggers>
                    <Trigger Property="IsKeyboardFocusWithin" Value="True">
                        <Setter TargetName="border" Property="BorderBrush" Value="{StaticResource Brush.Primary}"/>
                        <Setter TargetName="border" Property="BorderThickness" Value="2"/>
                    </Trigger>
                </ControlTemplate.Triggers>
            </ControlTemplate>
        </Setter.Value>
    </Setter>
</Style>

<!-- Buttons: one base template (flat, rounded, hover/pressed/disabled via
     opacity so it works identically regardless of the base color), three
     color variants layered on with BasedOn. -->
<Style x:Key="Btn.Base" TargetType="Button">
    <Setter Property="FontFamily" Value="Segoe UI"/>
    <Setter Property="FontSize" Value="13"/>
    <Setter Property="FontWeight" Value="SemiBold"/>
    <Setter Property="Cursor" Value="Hand"/>
    <Setter Property="Height" Value="38"/>
    <Setter Property="Padding" Value="16,0"/>
    <Setter Property="BorderThickness" Value="1"/>
    <Setter Property="Template">
        <Setter.Value>
            <ControlTemplate TargetType="Button">
                <Border x:Name="border" CornerRadius="6" Background="{TemplateBinding Background}"
                        BorderBrush="{TemplateBinding BorderBrush}" BorderThickness="{TemplateBinding BorderThickness}">
                    <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
                </Border>
                <ControlTemplate.Triggers>
                    <Trigger Property="IsMouseOver" Value="True">
                        <Setter TargetName="border" Property="Opacity" Value="0.9"/>
                    </Trigger>
                    <Trigger Property="IsPressed" Value="True">
                        <Setter TargetName="border" Property="Opacity" Value="0.75"/>
                    </Trigger>
                    <Trigger Property="IsEnabled" Value="False">
                        <Setter TargetName="border" Property="Opacity" Value="0.45"/>
                    </Trigger>
                </ControlTemplate.Triggers>
            </ControlTemplate>
        </Setter.Value>
    </Setter>
</Style>
<Style x:Key="Btn.Primary" TargetType="Button" BasedOn="{StaticResource Btn.Base}">
    <Setter Property="Background" Value="{StaticResource Brush.Primary}"/>
    <Setter Property="Foreground" Value="White"/>
    <Setter Property="BorderBrush" Value="{StaticResource Brush.Primary}"/>
</Style>
<Style x:Key="Btn.Secondary" TargetType="Button" BasedOn="{StaticResource Btn.Base}">
    <Setter Property="Background" Value="White"/>
    <Setter Property="Foreground" Value="{StaticResource Brush.TextPrimary}"/>
    <Setter Property="BorderBrush" Value="{StaticResource Brush.Border}"/>
</Style>
<Style x:Key="Btn.Danger" TargetType="Button" BasedOn="{StaticResource Btn.Base}">
    <Setter Property="Background" Value="{StaticResource Brush.Danger}"/>
    <Setter Property="Foreground" Value="White"/>
    <Setter Property="BorderBrush" Value="{StaticResource Brush.Danger}"/>
</Style>
<Style x:Key="Btn.Link" TargetType="Button" BasedOn="{StaticResource Btn.Base}">
    <Setter Property="Background" Value="Transparent"/>
    <Setter Property="Foreground" Value="{StaticResource Brush.Primary}"/>
    <Setter Property="BorderBrush" Value="Transparent"/>
    <Setter Property="FontWeight" Value="Normal"/>
    <Setter Property="Height" Value="Auto"/>
</Style>

<!-- Card: the one visual container every dialog's content sits inside,
     replacing the plain flat WinForms background. -->
<Style x:Key="Card" TargetType="Border">
    <Setter Property="Background" Value="{StaticResource Brush.Card}"/>
    <Setter Property="BorderBrush" Value="{StaticResource Brush.Border}"/>
    <Setter Property="BorderThickness" Value="1"/>
    <Setter Property="CornerRadius" Value="10"/>
    <Setter Property="Padding" Value="24"/>
    <Setter Property="Effect">
        <Setter.Value>
            <DropShadowEffect Color="#1F2430" Opacity="0.10" BlurRadius="18" ShadowDepth="3" Direction="270"/>
        </Setter.Value>
    </Setter>
</Style>

<!-- ComboBox / DatePicker / CheckBox: "light touch" styling (colors,
     spacing, typography via plain Setters) rather than a full
     ControlTemplate rewrite. WPF's native chrome for these three is
     already reasonably flat/modern on its own; a full custom popup/glyph
     re-skin is a nice-to-have for a later polish pass, not required to
     read as "modern" next to the fully re-templated TextBox/Button/Card. -->
<Style x:Key="Input.ComboBox" TargetType="ComboBox">
    <Setter Property="FontFamily" Value="Segoe UI"/>
    <Setter Property="FontSize" Value="13"/>
    <Setter Property="Height" Value="36"/>
    <Setter Property="Padding" Value="10,6"/>
    <Setter Property="Background" Value="White"/>
    <Setter Property="BorderBrush" Value="{StaticResource Brush.Border}"/>
    <!-- Same dark-mode-invisible-text fix as Input.TextBox above; an
         unset Foreground here resolves through ambient/system defaults
         (white text on a Dark-mode machine) against this control's
         hardcoded White Background. -->
    <Setter Property="Foreground" Value="{StaticResource Brush.TextPrimary}"/>
</Style>
<Style x:Key="Input.DatePicker" TargetType="DatePicker">
    <Setter Property="FontFamily" Value="Segoe UI"/>
    <Setter Property="FontSize" Value="13"/>
    <Setter Property="Height" Value="36"/>
    <Setter Property="Padding" Value="8,6"/>
    <Setter Property="Background" Value="White"/>
    <Setter Property="BorderBrush" Value="{StaticResource Brush.Border}"/>
    <Setter Property="Foreground" Value="{StaticResource Brush.TextPrimary}"/>
</Style>
<Style x:Key="Input.CheckBox" TargetType="CheckBox">
    <Setter Property="FontFamily" Value="Segoe UI"/>
    <Setter Property="FontSize" Value="13"/>
    <Setter Property="Foreground" Value="{StaticResource Brush.TextPrimary}"/>
    <Setter Property="VerticalContentAlignment" Value="Center"/>
</Style>
<!-- RadioButton needed its own Style (Input.CheckBox's TargetType="CheckBox"
     can't be applied to it) so every RadioButton in Show-SystemSettingsDialog
     gets the same explicit, theme-independent Foreground as every other
     input style above, instead of the dark-mode-invisible-text bug. -->
<Style x:Key="Input.RadioButton" TargetType="RadioButton">
    <Setter Property="FontFamily" Value="Segoe UI"/>
    <Setter Property="FontSize" Value="13"/>
    <Setter Property="Foreground" Value="{StaticResource Brush.TextPrimary}"/>
    <Setter Property="VerticalContentAlignment" Value="Center"/>
</Style>

<!-- Expander: used for the collapsible "PC info" section on the main
     window, replacing the old manual toggle-button + "shift every control
     below it by a hardcoded pixel amount" hack. Expander does this
     natively, so that whole class of positioning bug can't recur here. -->
<Style x:Key="Section.Expander" TargetType="Expander">
    <Setter Property="Background" Value="{StaticResource Brush.Card}"/>
    <Setter Property="BorderBrush" Value="{StaticResource Brush.Border}"/>
    <Setter Property="BorderThickness" Value="1"/>
    <Setter Property="Padding" Value="16"/>
    <Setter Property="HeaderTemplate">
        <Setter.Value>
            <DataTemplate>
                <TextBlock Text="{Binding}" FontFamily="Segoe UI" FontSize="13" FontWeight="SemiBold"
                           Foreground="#0B5FFF"/>
            </DataTemplate>
        </Setter.Value>
    </Setter>
</Style>

<!-- Field row: label (fixed width) + arbitrary input content, used for
     every "label: input" line on the main window. One Grid per row (not
     one shared Grid for the whole form), which is simpler to compose
     per-row content (a combo + two buttons on one row, a date picker + a
     checkbox on another) than threading everything through shared
     Grid.Row indices. -->
<Style x:Key="FieldRow" TargetType="Grid">
    <Setter Property="Margin" Value="0,0,0,14"/>
</Style>
<Style x:Key="FieldLabel" TargetType="TextBlock" BasedOn="{StaticResource Text.Label}">
    <Setter Property="VerticalAlignment" Value="Center"/>
</Style>
'@

# Splices $script:WpfDesignSystemXaml into a window's own <Window.Resources>
# (which must contain a literal "<!--DESIGN_SYSTEM-->" placeholder comment)
# and parses the result. Every WPF window in this file should be built
# through this helper, never raw XamlReader::Parse, so they all pick up the
# shared palette/styles above automatically.
function New-DesignedWindow {
    param([string]$WindowXaml)
    # Plain string .Replace(), not the -replace operator -- -replace's
    # replacement side treats $ specially (capture-group refs), which would
    # mangle the design system XAML the moment a future style adds a
    # dynamic-looking value.
    $full = $WindowXaml.Replace('<!--DESIGN_SYSTEM-->', $script:WpfDesignSystemXaml)
    return [Windows.Markup.XamlReader]::Parse($full)
}

# === Embedded resources (build.ps1 may replace these markers at compile time) ===
$_ecb64 = '##CONFIG_B64##'
# try/catch: invalid base64 chars in the marker cause FromBase64String to throw in
# dev/unbuilt mode (desired — falls through to sibling config.json); succeeds in the
# compiled .exe where build.ps1 has replaced the marker with real base64.
$script:embeddedConfig = try {
    [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($_ecb64))
} catch { '' }


# === Config management ======================================================
function Read-Config {
    # Start with the embedded/sibling config (token + defaultEmailDomain are
    # the values build.ps1 baked in; webAppUrl is the build-time default that
    # the user can later override via the Server Setup dialog).
    $base = $null
    # 1. Embedded at build time (build.ps1 replaces ##CONFIG## with the JSON
    #    body of client/config.json). This is the canonical source for a
    #    distributed .exe -- everything else is for dev convenience.
    if ($script:embeddedConfig -and $script:embeddedConfig -ne '##CONFIG##') {
        try { $base = $script:embeddedConfig | ConvertFrom-Json } catch {}
    }
    # 2. Sibling config.json -- used when the script is run directly (dev mode
    #    via launch.cmd) and the marker hasn't been replaced yet.
    if (-not $base) {
        $sd = if ($PSScriptRoot) { $PSScriptRoot } elseif ($MyInvocation.MyCommand.Path) { Split-Path -Parent $MyInvocation.MyCommand.Path } else { $null }
        $sibling = if ($sd) { Join-Path $sd 'config.json' } else { $null }
        if ($sibling -and (Test-Path $sibling)) {
            try {
                $c = Get-Content $sibling -Raw | ConvertFrom-Json
                if ($c.webAppUrl -notmatch 'PASTE_YOUR') { $base = $c }
            } catch {}
        }
    }
    # 3. Empty default -- triggers the Server Setup dialog at startup.
    if (-not $base) {
        $base = [pscustomobject]@{ webAppUrl = ''; token = ''; defaultEmailDomain = '' }
    }
    # 4. Per-machine URL override (saved by Show-ServerSetupDialog at runtime).
    #    The token + email-domain stay from the embedded config so the .exe
    #    can be retargeted at any backend without rebuilding.
    $override = Read-ServerOverride
    if ($override -and $override.webAppUrl) {
        $base.webAppUrl = $override.webAppUrl
    }
    return $base
}

function Get-ConfigDomain {
    if (-not $script:Config) { return '' }
    $d = $script:Config.defaultEmailDomain
    if (-not $d) { return '' }
    return ([string]$d).TrimStart('@').Trim()
}


function Test-ConfigValid {
    param($Cfg)
    if (-not $Cfg) { return $false }
    if (-not $Cfg.webAppUrl -or [string]::IsNullOrWhiteSpace($Cfg.webAppUrl)) { return $false }
    if ($Cfg.webAppUrl -match 'PASTE_YOUR') { return $false }
    if (-not $Cfg.token -or [string]::IsNullOrWhiteSpace($Cfg.token)) { return $false }
    # Server validates the token itself (returns Unauthorized if wrong),
    # so we no longer second-guess it client-side — any non-empty token
    # is considered "configured".
    return $true
}

# URL-only validity check (token isn't required for Bearer-auth flow). Used
# to decide whether to show the first-run Server Setup dialog.
function Test-ConfigUrlValid {
    param($Cfg)
    if (-not $Cfg) { return $false }
    if (-not $Cfg.webAppUrl -or [string]::IsNullOrWhiteSpace($Cfg.webAppUrl)) { return $false }
    if ($Cfg.webAppUrl -match 'PASTE_YOUR') { return $false }
    return $true
}

# === Server URL override (per-machine, persisted) ============================
# Lets the user point the .exe at any backend (DuckDNS, intranet, dev) without
# rebuilding. Saved to %LOCALAPPDATA%\ITAssetSync\server.json and applied as an
# override on top of the embedded config in Read-Config.
function Get-ServerOverridePath {
    $dir = Join-Path $env:LOCALAPPDATA 'ITAssetSync'
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    return (Join-Path $dir 'server.json')
}

function Read-ServerOverride {
    $p = Get-ServerOverridePath
    if (-not (Test-Path $p)) { return $null }
    try {
        $s = Get-Content $p -Raw | ConvertFrom-Json
        if ($s.webAppUrl) { return $s }
    } catch {}
    return $null
}

function Write-ServerOverride {
    param([string]$WebAppUrl)
    Get-ServerOverridePath | Out-Null
    @{ webAppUrl = $WebAppUrl } | ConvertTo-Json -Compress |
        Set-Content -Path (Get-ServerOverridePath) -Encoding UTF8
}

function Clear-ServerOverride {
    $p = Get-ServerOverridePath
    if (Test-Path $p) { Remove-Item $p -Force -ErrorAction SilentlyContinue }
}

# Lightweight connectivity check — does the URL respond with any HTTP status?
# 401 / 404 / etc. all count as "reachable" (server is up, just refused this
# specific request). Only DNS/connect/timeout failures are treated as bad.
function Test-ServerReachable {
    param([string]$Url)
    # Strip /exec and hit the login page (public, returns 200 unauthenticated)
    # -- avoids accidentally relying on /exec's auth semantics here.
    $base = $Url -replace '/exec/?$', ''
    if (-not $base.EndsWith('/')) { $base += '/' }
    try {
        $resp = Invoke-WebRequest -Uri ($base + 'login') -Method GET `
            -TimeoutSec 8 -ErrorAction Stop -UseBasicParsing
        return @{ ok = $true; status = [int]$resp.StatusCode; reason = '' }
    } catch [System.Net.WebException] {
        if ($_.Exception.Response) {
            return @{ ok = $true; status = [int]$_.Exception.Response.StatusCode; reason = '' }
        }
        return @{ ok = $false; status = 0; reason = $_.Exception.Message }
    } catch {
        return @{ ok = $false; status = 0; reason = $_.Exception.Message }
    }
}

# --- Server-authenticity signature check (anti-piracy) ----------------------
# Proves the configured URL is actually *our* server, not a look-alike
# backend someone stands up to dodge the licensing check. A shared static
# token can't do this -- it's just a string baked into the .exe, and a fake
# server the attacker controls has no obligation to check it at all. This
# uses a real challenge/response instead: send a fresh random nonce, ask the
# server to sign it with a private key that only the real server holds, and
# verify that signature against a public key baked into config.json at
# build time. A fake server has no way to produce a signature the embedded
# public key will accept, no matter how much of the .exe was reverse
# engineered -- RSA private keys can't be extracted from the .exe (they
# never leave the real server) or forged from valid signatures.
#
# RSAParameters (raw Modulus/Exponent) is used instead of PEM import because
# RSA.ImportFromPem() is .NET 5+/Core only -- PowerShell 5.1 (Windows
# PowerShell, what ps2exe compiles for) runs on .NET Framework, which lacks
# it. ImportParameters(RSAParameters) is the classic API and works on both.
function Test-ServerSignature {
    param([string]$Url)
    if (-not $script:Config.serverPublicKeyModulus -or -not $script:Config.serverPublicKeyExponent) {
        return $false
    }
    $base = $Url -replace '/exec/?$', ''
    if (-not $base.EndsWith('/')) { $base += '/' }
    try {
        $nonceBytes = New-Object byte[] 32
        [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($nonceBytes)
        $body = @{ nonce = [Convert]::ToBase64String($nonceBytes) } | ConvertTo-Json -Compress
        $resp = Invoke-RestMethod -Uri ($base + 'api/auth/verify-server') -Method Post `
            -Body $body -ContentType 'application/json' -TimeoutSec 8 -ErrorAction Stop -UseBasicParsing
        if (-not $resp.signature) { return $false }

        $rsaParams = New-Object System.Security.Cryptography.RSAParameters
        $rsaParams.Modulus = [Convert]::FromBase64String($script:Config.serverPublicKeyModulus)
        $rsaParams.Exponent = [Convert]::FromBase64String($script:Config.serverPublicKeyExponent)
        $rsa = [System.Security.Cryptography.RSA]::Create()
        $rsa.ImportParameters($rsaParams)
        return $rsa.VerifyData(
            $nonceBytes, [Convert]::FromBase64String($resp.signature),
            [System.Security.Cryptography.HashAlgorithmName]::SHA256,
            [System.Security.Cryptography.RSASignaturePadding]::Pkcs1)
    } catch {
        return $false
    }
}

# Combines the plain reachability check with the signature check into one
# result shaped exactly like Test-ServerReachable's, so callers don't need
# to change. A signature failure is deliberately reported with the exact
# same generic reason as a network failure -- never a distinct "signature
# invalid" message -- so someone probing a fake server against this gets no
# signal telling them which check actually failed.
#
# Skips the signature check entirely for localhost/127.0.0.1 -- same
# dev-build exception build.ps1 already uses for the placeholder-token
# check. Without this, everyday local backend development (a bare
# `uvicorn` run with no signing key configured) would refuse to let the
# collector past the connection check at all.
function Test-ServerAuthentic {
    param([string]$Url)
    $reach = Test-ServerReachable -Url $Url
    if (-not $reach.ok) { return $reach }
    if ($Url -match '(127\.0\.0\.1|localhost)') { return $reach }
    if (-not (Test-ServerSignature -Url $Url)) {
        return @{ ok = $false; status = 0; reason = 'ไม่สามารถเชื่อมต่อได้ กรุณาตรวจสอบ URL' }
    }
    return $reach
}

# === System info ============================================================
function Get-SystemInfo {
    $os   = Get-CimInstance Win32_OperatingSystem
    $bios = Get-CimInstance Win32_BIOS
    $cpu  = Get-CimInstance Win32_Processor | Select-Object -First 1

    $ramBytes = (Get-CimInstance Win32_PhysicalMemory | Measure-Object Capacity -Sum).Sum
    $ramGB    = if ($ramBytes) { [math]::Round($ramBytes / 1GB, 0) } else { 0 }

    # Storage — enumerate ALL physical disks (not just the system disk).
    # Format: "NVMe SSD 477 GB [SN: PQRS123] | SSD 931 GB [SN: ABCD456]"
    # so admins can see a 2-NVMe laptop properly + identify replacements
    # by serial number.
    $diskDesc = ''
    try {
        $diskList = @()
        Get-PhysicalDisk -ErrorAction Stop | Sort-Object DeviceId | ForEach-Object {
            $sizeGB = [math]::Round($_.Size / 1GB, 0)
            if ($sizeGB -le 0) { return }
            # MediaType is more useful when combined with BusType -- NVMe
            # SSDs show MediaType="SSD" + BusType="NVMe", which we want to
            # surface as "NVMe SSD".
            $media = if ($_.MediaType -and $_.MediaType -ne 'Unspecified') { $_.MediaType } else { 'Disk' }
            $bus   = if ($_.BusType) { [string]$_.BusType } else { '' }
            $type  = if ($media -eq 'SSD' -and $bus -eq 'NVMe') { 'NVMe SSD' } else { $media }
            $sn    = if ($_.SerialNumber) { ($_.SerialNumber).Trim() } else { '' }
            $entry = "$type $sizeGB GB"
            if ($sn) { $entry += " [SN: $sn]" }
            $diskList += $entry
        }
        if ($diskList.Count -gt 0) { $diskDesc = ($diskList -join ' | ') }
    } catch {}
    if (-not $diskDesc) {
        # Fallback for systems where Get-PhysicalDisk isn't available
        # (very old Windows / locked-down VMs)
        $logical = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$($os.SystemDrive)'"
        if ($logical) { $diskDesc = "Disk $([math]::Round($logical.Size / 1GB, 0)) GB" }
    }

    # Brand / Model -- Win32_ComputerSystem gives manufacturer; for the
    # human-friendly model name Lenovo specifically stores it in
    # Win32_ComputerSystemProduct.Version (Manufacturer.Model returns the
    # MTM code like "20XW00DAUS" which means nothing to admins).
    $brand = ''
    $model = ''
    try {
        $cs  = Get-CimInstance Win32_ComputerSystem -ErrorAction Stop
        $csp = Get-CimInstance Win32_ComputerSystemProduct -ErrorAction Stop
        $brand = if ($cs.Manufacturer) { ($cs.Manufacturer).Trim() } else { '' }
        # Prefer csp.Version when it's a real string (Lenovo, some HPs).
        # Skip placeholder values seen on Dell/desktops.
        $version = if ($csp.Version) { ($csp.Version).Trim() } else { '' }
        $isPlaceholder = ($version -eq '' -or
                          $version -match '^(SystemProductName|To Be Filled By O\.E\.M\.|Default string|None|N/A)$')
        $model = if (-not $isPlaceholder) { $version } else {
                    if ($cs.Model) { ($cs.Model).Trim() } else { '' }
                 }
    } catch {}

    # CPU Gen — derive from the CPU string so admins see "GEN 13" without
    # a separate manual field. Intel marketing pattern: "13th Gen Intel(R)
    # Core(TM) i5-13420H". Falls back to the i_-NNNNN model number when
    # "Nth Gen" is missing (older silicon).
    $cpuName = ($cpu.Name -replace '\s+', ' ').Trim()
    $cpuGen = ''
    if ($cpuName -match '(\d+)(st|nd|rd|th)\s+Gen') {
        $cpuGen = "GEN $($matches[1])"
    } elseif ($cpuName -match 'i[3579][- ](\d{4,5})') {
        # i5-13420H → "13" ; i7-9700K → "9"
        $modelNum = $matches[1]
        $genDigits = if ($modelNum.Length -ge 5) { $modelNum.Substring(0, 2) } else { $modelNum.Substring(0, 1) }
        if ($genDigits -match '^\d+$') { $cpuGen = "GEN $genDigits" }
    } elseif ($cpuName -match 'Ryzen\s+\d+\s+(\d)(\d{3})') {
        # AMD Ryzen N XXXX — first digit of the 4-digit model is the gen
        $cpuGen = "Ryzen $($matches[1])000"
    }

    # Mainboard
    $mainboard = ''
    try {
        $mb = Get-CimInstance Win32_BaseBoard -ErrorAction Stop
        $mainboard = ("{0} {1}" -f $mb.Manufacturer, $mb.Product) -replace '\s+', ' '
        $mainboard = $mainboard.Trim()
    } catch {}

    # GPU(s)
    $gpuStr = ''
    try {
        $gpuStr = ((Get-CimInstance Win32_VideoController -ErrorAction Stop |
            Where-Object { $_.Name -and $_.Name -notmatch 'Basic Display' } |
            Select-Object -ExpandProperty Name -Unique) -join ', ')
    } catch {}

    # BIOS version + release date
    $biosVer = ''
    try {
        $biosVer = $bios.SMBIOSBIOSVersion
        if ($bios.ReleaseDate) {
            $biosDate = $bios.ReleaseDate.ToString('yyyy-MM-dd')
            $biosVer = "$biosVer ($biosDate)"
        }
    } catch {}

    # Windows activation status
    $windowsActivation = 'Unknown'
    try {
        $slp = Get-CimInstance -ClassName SoftwareLicensingProduct `
            -Filter "ApplicationID='55c92734-d682-4d71-983e-d6ec3f16059f' AND PartialProductKey IS NOT NULL" `
            -ErrorAction Stop | Select-Object -First 1
        if ($slp) {
            $windowsActivation = switch ($slp.LicenseStatus) {
                0 { 'Unlicensed' }
                1 { 'Activated' }
                2 { 'OOB Grace' }
                3 { 'OOT Grace' }
                4 { 'Non-Genuine' }
                5 { 'Notification' }
                6 { 'Extended Grace' }
                default { "Status $($slp.LicenseStatus)" }
            }
        }
    } catch {}

    # RAM slots
    $slotsUsed = 0; $slotsMax = 0
    try {
        $slotsUsed = @(Get-CimInstance Win32_PhysicalMemory -ErrorAction Stop).Count
        $slotsMax = (Get-CimInstance Win32_PhysicalMemoryArray -ErrorAction Stop |
            Measure-Object -Property MemoryDevices -Sum).Sum
    } catch {}
    $ramSlots = "$slotsUsed / $slotsMax"

    # MAC addresses — physical adapters only (skip virtual/loopback).
    $macStr = ''
    try {
        $macs = Get-NetAdapter -ErrorAction Stop |
            Where-Object { $_.HardwareInterface -eq $true -and $_.Status -ne 'Not Present' } |
            Sort-Object InterfaceIndex |
            Select-Object -ExpandProperty MacAddress
        if ($macs) {
            $macStr = ($macs | ForEach-Object { $_ -replace '-', ':' }) -join ', '
        }
    } catch {
        try {
            $macs = Get-CimInstance Win32_NetworkAdapterConfiguration -ErrorAction Stop |
                Where-Object { $_.MACAddress -and $_.IPEnabled } |
                Select-Object -ExpandProperty MACAddress
            if ($macs) { $macStr = $macs -join ', ' }
        } catch {}
    }

    $serial = if ($bios.SerialNumber) { ($bios.SerialNumber).Trim() } else { '' }
    if (-not $serial -or $serial -match '^(To be filled|Default string|System Serial Number|None)$') {
        $cs = Get-CimInstance Win32_ComputerSystemProduct
        if ($cs -and $cs.UUID) { $serial = $cs.UUID }
    }

    # If Win32_ComputerSystem gave us nothing useful, fall back to the
    # mainboard manufacturer / product (Win32_BaseBoard). Most BTO laptops
    # echo the same brand on both, so the user still sees something sane.
    if (-not $brand -and $mainboard) {
        $parts = $mainboard -split ' ', 2
        if ($parts.Length -ge 1) { $brand = $parts[0] }
        if ($parts.Length -ge 2 -and -not $model) { $model = $parts[1] }
    }

    return [pscustomobject]@{
        PCName            = $env:COMPUTERNAME
        SerialNumber      = $serial
        Brand             = $brand
        Model             = $model
        Mainboard         = $mainboard
        BIOSVersion       = $biosVer
        CPU               = $cpuName
        CPUGen            = $cpuGen
        GPU               = $gpuStr
        RAM               = "$ramGB GB"
        RAMSlots          = $ramSlots
        Storage           = $diskDesc
        OS                = "$($os.Caption) $($os.OSArchitecture)".Trim()
        OSBuild           = $os.BuildNumber
        WindowsActivation = $windowsActivation
        MacAddress        = $macStr
        CurrentUser       = $env:USERNAME
    }
}

# === Phase B: Bearer token cache + login ====================================
function Get-ExeDirectory {
    # Prefer actively scanning removable drives for this exe's own filename
    # over trusting what the OS reports about the running process.
    # MainModule.FileName / $PSCommandPath can be wrong on some machines --
    # certain endpoint security agents sandbox/observe unsigned exes on
    # first run and report a redirected path for the process, not the real
    # USB location. That silently broke "follow the USB across machines":
    # each such machine ended up caching its own local session instead of
    # sharing the one on the stick. Scanning drives directly is a plain
    # filesystem enumeration, not process introspection, so it isn't
    # affected by that redirection.
    $exeName = if ($PSCommandPath -and (Test-Path $PSCommandPath)) {
        Split-Path -Leaf $PSCommandPath
    } else {
        Split-Path -Leaf ([System.Diagnostics.Process]::GetCurrentProcess().MainModule.FileName)
    }
    try {
        foreach ($drive in [System.IO.DriveInfo]::GetDrives()) {
            if ($drive.DriveType -ne [System.IO.DriveType]::Removable -or -not $drive.IsReady) { continue }
            $candidate = Join-Path $drive.RootDirectory.FullName $exeName
            if (Test-Path $candidate) { return $drive.RootDirectory.FullName.TrimEnd('\') }
        }
    } catch {}
    # Not found on removable media (e.g. dev testing from a local folder, or
    # the exe was copied off the USB onto the machine's own disk) -- fall
    # back to wherever the OS says the process is running from, same
    # technique Restart-Elevated uses to find itself for the UAC re-launch.
    if ($PSCommandPath -and (Test-Path $PSCommandPath)) {
        return (Split-Path -Parent $PSCommandPath)
    }
    return (Split-Path -Parent ([System.Diagnostics.Process]::GetCurrentProcess().MainModule.FileName))
}

# Cache the Bearer token in a folder next to the exe itself -- not
# %LOCALAPPDATA% -- so a logged-in session follows the USB stick from
# machine to machine. IT carries one USB between many end-user PCs and
# expects to log in once, not once per machine; %LOCALAPPDATA% is scoped to
# whichever PC last ran it, which is exactly the "asks to login every time
# on a new machine" complaint this fixes. Falls back to %LOCALAPPDATA% if
# the exe's own folder can't be written to (e.g. a write-protected USB).
function Get-SessionPath {
    $dir = Join-Path (Get-ExeDirectory) 'ITAssetSync-data'
    try {
        if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force -ErrorAction Stop | Out-Null }
        return (Join-Path $dir 'session.json')
    } catch {
        $fallback = Join-Path $env:LOCALAPPDATA 'ITAssetSync'
        if (-not (Test-Path $fallback)) { New-Item -ItemType Directory -Path $fallback -Force | Out-Null }
        return (Join-Path $fallback 'session.json')
    }
}

function Read-Session {
    $p = Get-SessionPath
    if (-not (Test-Path $p)) { return $null }
    try {
        $s = Get-Content $p -Raw | ConvertFrom-Json
        if (-not $s.token) { return $null }
        if ($s.expires_at) {
            try {
                $exp = [datetime]::Parse($s.expires_at)
                if ((Get-Date).ToUniversalTime() -ge $exp) { return $null }
            } catch {}
        }
        return $s
    } catch { return $null }
}

function Write-Session { param($Session) Get-SessionPath | Out-Null
    ($Session | ConvertTo-Json -Compress) | Set-Content -Path (Get-SessionPath) -Encoding UTF8
}

function Clear-Session {
    $p = Get-SessionPath
    if (Test-Path $p) { Remove-Item $p -Force -ErrorAction SilentlyContinue }
    $script:Session = $null
}

# Derive the auth-API base URL from the configured webAppUrl. The Apps-Script
# era used `webAppUrl = .../exec`; the FastAPI era uses the same path. Strip
# `/exec` to get the server root.
function Get-AuthBase {
    $url = $script:Config.webAppUrl
    if (-not $url) { return '' }
    return ($url -replace '/exec/?$', '')
}

function Show-ServerSetupDialog {
    param([string]$InitialError = '')
    # First-run / change-server dialog. Asks the user for the backend URL,
    # verifies the URL responds, then persists it to %LOCALAPPDATA% so the
    # next launch skips straight to the login screen. Returns $true on
    # successful save, $false if the user cancelled. WPF rewrite -- see
    # CLAUDE.md "UI redesign"; contract (params/return value) unchanged so
    # every caller (entry point, Ensure-LoggedIn) needed no changes.
    $xaml = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="IT Asset Sync — ตั้งค่าเซิร์ฟเวอร์"
        Width="480" SizeToContent="Height"
        WindowStartupLocation="CenterScreen"
        ResizeMode="NoResize"
        ShowInTaskbar="True"
        FontFamily="Segoe UI"
        Background="#F5F7FA">
  <Window.Resources>
    <!--DESIGN_SYSTEM-->
  </Window.Resources>
  <Border Style="{StaticResource Card}" Margin="20">
    <StackPanel>
      <TextBlock Text="เชื่อมต่อระบบ IT" Style="{StaticResource Text.Title}"/>
      <TextBlock Text="กรอก URL ของระบบที่บริษัทตั้งไว้ — โปรแกรมจะทดสอบเชื่อมต่อก่อนจดจำไว้"
                 Style="{StaticResource Text.Caption}" Margin="0,8,0,20"/>
      <TextBlock Text="URL ของระบบ" Style="{StaticResource Text.Label}" Margin="0,0,0,6"/>
      <TextBox x:Name="tbUrl" Style="{StaticResource Input.TextBox}"/>
      <TextBlock Text="ตัวอย่าง: https://yourname.duckdns.org  หรือ  https://it.yourcompany.com"
                 Style="{StaticResource Text.Caption}" Margin="0,6,0,0"/>
      <TextBlock x:Name="lblStatus" Style="{StaticResource Text.Status}" Margin="0,14,0,0" MinHeight="36"/>
      <StackPanel Orientation="Horizontal" HorizontalAlignment="Right" Margin="0,16,0,0">
        <Button x:Name="btnCancel" Content="ออก" Style="{StaticResource Btn.Secondary}" Width="90" Margin="0,0,10,0" IsCancel="True"/>
        <Button x:Name="btnTest" Content="ทดสอบและบันทึก" Style="{StaticResource Btn.Primary}" Width="160" IsDefault="True"/>
      </StackPanel>
    </StackPanel>
  </Border>
</Window>
'@
    $window = New-DesignedWindow -WindowXaml $xaml
    $tbUrl     = $window.FindName('tbUrl')
    $lblStatus = $window.FindName('lblStatus')
    $btnTest   = $window.FindName('btnTest')
    $btnCancel = $window.FindName('btnCancel')

    if ($script:Config -and $script:Config.webAppUrl -and $script:Config.webAppUrl -notmatch 'PASTE_YOUR') {
        $tbUrl.Text = $script:Config.webAppUrl
    }
    if ($InitialError) {
        $lblStatus.Foreground = [System.Windows.Media.Brushes]::Firebrick
        $lblStatus.Text = $InitialError
    }

    # IsCancel="True" above already sets DialogResult=$false and closes on
    # click or Escape -- no explicit handler needed for btnCancel.

    $btnTest.Add_Click({
        $url = $tbUrl.Text.Trim()
        if (-not $url) {
            $lblStatus.Foreground = [System.Windows.Media.Brushes]::Firebrick
            $lblStatus.Text = 'กรุณากรอก URL'
            return
        }
        # Normalize: must start with http(s):// and end with /exec
        if ($url -notmatch '^https?://') {
            $url = 'https://' + $url
        }
        if ($url -notmatch '/exec/?$') {
            $url = $url.TrimEnd('/') + '/exec'
        }
        $lblStatus.Foreground = [System.Windows.Media.Brushes]::Gray
        $lblStatus.Text = 'กำลังทดสอบเชื่อมต่อ...'
        $btnTest.IsEnabled = $false
        # WPF equivalent of Form.Refresh() -- force a render pass so the
        # status text is actually on screen before the blocking HTTP call.
        $window.Dispatcher.Invoke([action]{}, [System.Windows.Threading.DispatcherPriority]::Render)
        $r = Test-ServerAuthentic -Url $url
        $btnTest.IsEnabled = $true
        if ($r.ok) {
            Write-ServerOverride -WebAppUrl $url
            $script:Config.webAppUrl = $url
            # Different server = different sessions; drop any cached Bearer.
            Clear-Session
            $lblStatus.Foreground = [System.Windows.Media.SolidColorBrush]::new([System.Windows.Media.Color]::FromRgb(0x16,0xA3,0x4A))
            $lblStatus.Text = "เชื่อมต่อสำเร็จ — ($($r.status)) บันทึก URL แล้ว"
            $window.Dispatcher.Invoke([action]{}, [System.Windows.Threading.DispatcherPriority]::Render)
            Start-Sleep -Milliseconds 700
            $window.DialogResult = $true
        } else {
            $lblStatus.Foreground = [System.Windows.Media.Brushes]::Firebrick
            $reason = if ($r.reason.Length -gt 120) { $r.reason.Substring(0, 120) + '...' } else { $r.reason }
            $lblStatus.Text = "เชื่อมต่อไม่ได้:`r`n$reason"
        }
    })

    $result = $window.ShowDialog()
    return [bool]$result
}

function Show-LoginDialog {
    # WPF rewrite -- see CLAUDE.md "UI redesign". Return value (bool) unchanged.
    $serverDisplay = if ($script:Config -and $script:Config.webAppUrl) {
        ($script:Config.webAppUrl -replace '/exec/?$', '')
    } else { '(ยังไม่ตั้งค่าเซิร์ฟเวอร์)' }

    $xaml = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="IT Asset Sync — เข้าสู่ระบบ"
        Width="400" SizeToContent="Height"
        WindowStartupLocation="CenterScreen"
        ResizeMode="NoResize"
        FontFamily="Segoe UI"
        Background="#F5F7FA">
  <Window.Resources>
    <!--DESIGN_SYSTEM-->
  </Window.Resources>
  <Border Style="{StaticResource Card}" Margin="20">
    <StackPanel>
      <TextBlock x:Name="lblServer" Style="{StaticResource Text.Caption}" Margin="0,0,0,16"/>
      <TextBlock Text="ชื่อผู้ใช้" Style="{StaticResource Text.Label}" Margin="0,0,0,6"/>
      <TextBox x:Name="tbUser" Style="{StaticResource Input.TextBox}"/>
      <TextBlock Text="รหัสผ่าน" Style="{StaticResource Text.Label}" Margin="0,14,0,6"/>
      <Grid>
        <Grid.ColumnDefinitions><ColumnDefinition Width="*"/><ColumnDefinition Width="Auto"/></Grid.ColumnDefinitions>
        <Grid Grid.Column="0">
          <PasswordBox x:Name="tbPass" Style="{StaticResource Input.PasswordBox}"/>
          <TextBox x:Name="tbPassVisible" Style="{StaticResource Input.TextBox}" Visibility="Collapsed"/>
        </Grid>
        <Button x:Name="btnShowPass" Grid.Column="1" Content="แสดง" Style="{StaticResource Btn.Secondary}" Width="64" Height="36" Margin="8,0,0,0"/>
      </Grid>
      <TextBlock x:Name="lblStatus" Style="{StaticResource Text.Status}" Margin="0,14,0,0" MinHeight="36"/>
      <StackPanel Orientation="Horizontal" HorizontalAlignment="Right" Margin="0,10,0,0">
        <Button x:Name="btnCancel" Content="ยกเลิก" Style="{StaticResource Btn.Secondary}" Width="100" Margin="0,0,10,0" IsCancel="True"/>
        <Button x:Name="btnLogin" Content="เข้าสู่ระบบ" Style="{StaticResource Btn.Primary}" Width="130" IsDefault="True"/>
      </StackPanel>
      <Button x:Name="lnkChange" Content="เปลี่ยน URL ของเซิร์ฟเวอร์" Style="{StaticResource Btn.Link}"
              HorizontalAlignment="Center" Margin="0,14,0,0"/>
    </StackPanel>
  </Border>
</Window>
'@
    $window        = New-DesignedWindow -WindowXaml $xaml
    $lblServer     = $window.FindName('lblServer')
    $tbUser        = $window.FindName('tbUser')
    $tbPass        = $window.FindName('tbPass')
    $tbPassVisible = $window.FindName('tbPassVisible')
    $btnShowPass   = $window.FindName('btnShowPass')
    $lblStatus     = $window.FindName('lblStatus')
    $btnLogin      = $window.FindName('btnLogin')
    $btnCancel     = $window.FindName('btnCancel')
    $lnkChange     = $window.FindName('lnkChange')

    $lblServer.Text = 'เซิร์ฟเวอร์: ' + $serverDisplay

    # "แสดง/ซ่อน" password toggle -- same PasswordBox/TextBox-pair pattern as
    # Show-SystemSettingsDialog item 7 (WPF's PasswordBox has no plain-text
    # display mode at all), read back at submit time via the same shared
    # Get-PasswordFieldText helper.
    $btnShowPass.Add_Click({
        if ($tbPass.Visibility -eq [System.Windows.Visibility]::Visible) {
            $tbPassVisible.Text = $tbPass.Password
            $tbPass.Visibility = 'Collapsed'; $tbPassVisible.Visibility = 'Visible'
            $btnShowPass.Content = 'ซ่อน'
        } else {
            $tbPass.Password = $tbPassVisible.Text
            $tbPassVisible.Visibility = 'Collapsed'; $tbPass.Visibility = 'Visible'
            $btnShowPass.Content = 'แสดง'
        }
    })

    # IsCancel="True" on btnCancel already sets DialogResult=$false and closes.

    # "เปลี่ยน URL" -- escape hatch when the user is on the wrong server or
    # the saved URL has gone stale. Sets a script-level flag that
    # Ensure-LoggedIn picks up, runs the Server Setup dialog, then re-shows
    # the login form pointing at the new URL.
    $lnkChange.Add_Click({
        $script:LoginRequestChangeUrl = $true
        $window.DialogResult = $false
    })

    $btnLogin.Add_Click({
        $lblStatus.Foreground = [System.Windows.Media.Brushes]::Gray
        $lblStatus.Text = 'กำลังเข้าสู่ระบบ...'
        $window.Dispatcher.Invoke([action]{}, [System.Windows.Threading.DispatcherPriority]::Render)
        $authBase = Get-AuthBase
        if (-not $authBase) {
            $lblStatus.Foreground = [System.Windows.Media.Brushes]::Firebrick
            $lblStatus.Text = 'config ไม่ถูกต้อง'
            return
        }
        try {
            $pw = Get-PasswordFieldText -PasswordBox $tbPass -PlainTextBox $tbPassVisible
            $body = @{ username = $tbUser.Text.Trim(); password = $pw;
                       label = $env:COMPUTERNAME } | ConvertTo-Json -Compress
            $r = Invoke-RestMethod -Uri "$authBase/api/auth/login" -Method Post `
                -Body $body -ContentType 'application/json' -TimeoutSec 30 -UseBasicParsing
            if ($r.token) {
                $script:Session = $r
                Write-Session $r
                $window.DialogResult = $true
            } else {
                $lblStatus.Foreground = [System.Windows.Media.Brushes]::Firebrick
                $lblStatus.Text = 'การเข้าสู่ระบบล้มเหลว'
            }
        } catch {
            $msg = $_.Exception.Message
            if ($_.Exception.Response) {
                try {
                    $stream = $_.Exception.Response.GetResponseStream()
                    $reader = New-Object System.IO.StreamReader($stream)
                    $body = $reader.ReadToEnd()
                    if ($body -match '"error":\s*"([^"]+)"') { $msg = $matches[1] }
                } catch {}
            }
            $lblStatus.Foreground = [System.Windows.Media.Brushes]::Firebrick
            $lblStatus.Text = 'ผิดพลาด: ' + $msg
        }
    })

    $result = $window.ShowDialog()
    return [bool]$result
}

# Ensure a valid Bearer is available — try cache first, fall back to dialog.
# Returns $true if logged in, $false if user cancelled outright.
# If the user clicked "เปลี่ยน URL" in the login dialog, runs the Server
# Setup dialog and loops back to login pointing at the new URL.
function Ensure-LoggedIn {
    if ($script:Session -and $script:Session.token) { return $true }
    $cached = Read-Session
    if ($cached) { $script:Session = $cached; return $true }
    while ($true) {
        $script:LoginRequestChangeUrl = $false
        $ok = Show-LoginDialog
        if ($ok) { return $true }
        if (-not $script:LoginRequestChangeUrl) { return $false }
        # User asked to change server. Run setup -> re-read config -> retry.
        $setupOk = Show-ServerSetupDialog
        if (-not $setupOk) { return $false }
        $script:Config = Read-Config
    }
}

# === Web App client ==========================================================
function Invoke-HttpUtf8 {
    param(
        [string]$Uri,
        [string]$Method = 'GET',
        [hashtable]$Headers = @{},
        [string]$BodyJson = $null
    )
    $req = [System.Net.HttpWebRequest]::Create($Uri)
    $req.Method = $Method
    $req.Timeout = 30000
    $req.AllowAutoRedirect = $true
    $req.MaximumAutomaticRedirections = 10
    foreach ($k in $Headers.Keys) { $req.Headers[$k] = $Headers[$k] }
    if ($BodyJson) {
        $req.ContentType = 'application/json; charset=utf-8'
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($BodyJson)
        $req.ContentLength = $bytes.Length
        $reqStream = $req.GetRequestStream()
        $reqStream.Write($bytes, 0, $bytes.Length)
        $reqStream.Close()
    }
    try {
        $resp = $req.GetResponse()
    } catch [System.Net.WebException] {
        $errResp = $_.Exception.Response
        if ($errResp) {
            $errReader = New-Object System.IO.StreamReader($errResp.GetResponseStream(), [System.Text.Encoding]::UTF8)
            $errBody = $errReader.ReadToEnd(); $errReader.Close()
            throw "HTTP $([int]$errResp.StatusCode): $errBody"
        }
        throw
    }
    $reader = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
    $text = $reader.ReadToEnd()
    $reader.Close()
    $resp.Dispose()
    return $text | ConvertFrom-Json
}

function Invoke-WebApp {
    param(
        [Parameter(Mandatory)] [string]$Action,
        [hashtable]$Body = @{},
        [ValidateSet('GET','POST')] [string]$Method = 'GET'
    )

    $headers = @{}
    if ($script:Session -and $script:Session.token) {
        $headers['Authorization'] = 'Bearer ' + $script:Session.token
    }

    if ($Method -eq 'POST') {
        $payload = @{ token = $script:Config.token; action = $Action }
        foreach ($k in $Body.Keys) { $payload[$k] = $Body[$k] }
        $json = $payload | ConvertTo-Json -Depth 10 -Compress
        try {
            return Invoke-HttpUtf8 -Uri $script:Config.webAppUrl -Method POST -Headers $headers -BodyJson $json
        } catch [System.Net.WebException] {
            if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 401) { Clear-Session }
            throw
        }
    }

    $qs = New-Object System.Text.StringBuilder
    [void]$qs.Append('?token=').Append([uri]::EscapeDataString($script:Config.token))
    [void]$qs.Append('&action=').Append([uri]::EscapeDataString($Action))
    foreach ($k in $Body.Keys) {
        [void]$qs.Append('&').Append($k).Append('=').Append([uri]::EscapeDataString([string]$Body[$k]))
    }
    try {
        return Invoke-HttpUtf8 -Uri ($script:Config.webAppUrl + $qs.ToString()) -Headers $headers
    } catch [System.Net.WebException] {
        if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 401) { Clear-Session }
        throw
    }
}

# === Settings dialog ========================================================
# === Main window ============================================================
function Show-MainWindow {
    # WPF rewrite -- see CLAUDE.md "UI redesign". All logic below
    # (Sync-FromServer, Apply-EmployeeLock, Sync-SelectedEmployee,
    # Update-Preview, Update-FormState, every button handler) is the exact
    # same business logic as before, just reading/writing WPF properties
    # (.IsEnabled not .Enabled, .IsChecked not .Checked, .IsReadOnly not
    # .ReadOnly, .SelectedDate not .Value, Brushes not Color) instead of
    # WinForms ones. The manual "$script:y" pixel-position bookkeeping and
    # the pcInfoPanel-toggle "shift every control below it" hack are both
    # gone entirely -- a StackPanel-in-ScrollViewer layout and a native
    # WPF Expander make both unnecessary.
    param($SysInfo)

    $script:Options     = $null
    $script:Existing    = $null
    $script:SelectedEmp = $null

    function Sync-FromServer {
        if (-not (Test-ConfigValid $script:Config)) { return $false }
        try {
            $r = Invoke-WebApp -Action 'getOptions'
            if ($r.ok) { $script:Options = $r } else { return $false }
            if ($SysInfo.SerialNumber) {
                $r2 = Invoke-WebApp -Action 'getAsset' -Body @{ serial = $SysInfo.SerialNumber }
                if ($r2.ok) { $script:Existing = $r2.asset }
            }
            return $true
        } catch {
            return $false
        }
    }

    Sync-FromServer | Out-Null

    $xaml = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="IT Asset Sync"
        Width="680" Height="820" MinWidth="540" MinHeight="560"
        WindowStartupLocation="CenterScreen"
        ResizeMode="CanResize"
        FontFamily="Segoe UI"
        Background="#F5F7FA">
  <Window.Resources>
    <!--DESIGN_SYSTEM-->
  </Window.Resources>
  <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>

    <ScrollViewer Grid.Row="0" VerticalScrollBarVisibility="Auto" Padding="20,20,20,8">
      <StackPanel MaxWidth="760" HorizontalAlignment="Stretch">

        <Expander x:Name="expPcInfo" Header="ข้อมูลเครื่อง" Style="{StaticResource Section.Expander}" IsExpanded="False" Margin="0,0,0,16">
          <StackPanel x:Name="pcInfoPanel" Margin="0,14,0,0"/>
        </Expander>

        <Border Style="{StaticResource Card}">
          <StackPanel>
            <TextBlock Text="ข้อมูลผู้ใช้ (กรุณากรอก)" Style="{StaticResource Text.Section}" Margin="0,0,0,14"/>

            <CheckBox x:Name="cbStock" Content="📦 เก็บเป็นสต็อก (ไม่ผูกกับผู้ใช้)" Style="{StaticResource Input.CheckBox}" Margin="0,0,0,16"/>

            <Grid Style="{StaticResource FieldRow}">
              <Grid.ColumnDefinitions><ColumnDefinition Width="150"/><ColumnDefinition Width="*"/></Grid.ColumnDefinitions>
              <TextBlock Grid.Column="0" Text="ชื่อผู้ใช้" Style="{StaticResource FieldLabel}"/>
              <ComboBox x:Name="cbUser" Grid.Column="1" Style="{StaticResource Input.ComboBox}" IsEditable="True"/>
            </Grid>

            <Grid Style="{StaticResource FieldRow}">
              <Grid.ColumnDefinitions><ColumnDefinition Width="150"/><ColumnDefinition Width="*"/></Grid.ColumnDefinitions>
              <TextBlock Grid.Column="0" Text="แผนก" Style="{StaticResource FieldLabel}"/>
              <ComboBox x:Name="cbDept" Grid.Column="1" Style="{StaticResource Input.ComboBox}"/>
            </Grid>

            <Grid Style="{StaticResource FieldRow}">
              <Grid.ColumnDefinitions><ColumnDefinition Width="150"/><ColumnDefinition Width="*"/></Grid.ColumnDefinitions>
              <TextBlock Grid.Column="0" Text="สาขา" Style="{StaticResource FieldLabel}"/>
              <ComboBox x:Name="cbBranch" Grid.Column="1" Style="{StaticResource Input.ComboBox}"/>
            </Grid>

            <Grid Style="{StaticResource FieldRow}">
              <Grid.ColumnDefinitions><ColumnDefinition Width="150"/><ColumnDefinition Width="*"/></Grid.ColumnDefinitions>
              <TextBlock Grid.Column="0" Text="อีเมล" Style="{StaticResource FieldLabel}"/>
              <TextBox x:Name="tbEmail" Grid.Column="1" Style="{StaticResource Input.TextBox}"/>
            </Grid>

            <Grid Style="{StaticResource FieldRow}">
              <Grid.ColumnDefinitions><ColumnDefinition Width="150"/><ColumnDefinition Width="*"/></Grid.ColumnDefinitions>
              <TextBlock Grid.Column="0" Text="เบอร์โทร" Style="{StaticResource FieldLabel}"/>
              <TextBox x:Name="tbPhone" Grid.Column="1" Style="{StaticResource Input.TextBox}"/>
            </Grid>

            <Grid Style="{StaticResource FieldRow}">
              <Grid.ColumnDefinitions><ColumnDefinition Width="150"/><ColumnDefinition Width="*"/></Grid.ColumnDefinitions>
              <TextBlock Grid.Column="0" Text="Telegram ID" Style="{StaticResource FieldLabel}" VerticalAlignment="Top" Margin="0,8,0,0"/>
              <StackPanel Grid.Column="1">
                <TextBox x:Name="tbTelegram" Style="{StaticResource Input.TextBox}"/>
                <TextBlock Text="(ไม่บังคับ — ถาม IT ว่าใช้บอทตัวไหน แล้วพิมพ์ /myid; หรือปล่อยว่างก็ได้)"
                           Style="{StaticResource Text.Caption}" Margin="2,4,0,0"/>
              </StackPanel>
            </Grid>

            <Grid Style="{StaticResource FieldRow}">
              <Grid.ColumnDefinitions><ColumnDefinition Width="150"/><ColumnDefinition Width="*"/></Grid.ColumnDefinitions>
              <TextBlock Grid.Column="0" Text="โปรแกรมป้องกันไวรัส" Style="{StaticResource FieldLabel}"/>
              <Grid Grid.Column="1">
                <Grid.ColumnDefinitions>
                  <ColumnDefinition Width="*"/>
                  <ColumnDefinition Width="Auto"/>
                  <ColumnDefinition Width="Auto"/>
                </Grid.ColumnDefinitions>
                <ComboBox x:Name="cbAV" Grid.Column="0" Style="{StaticResource Input.ComboBox}" Margin="0,0,8,0"/>
                <Button x:Name="btnAddAV" Grid.Column="1" Content="+ เพิ่ม" Style="{StaticResource Btn.Secondary}" Width="70" Height="36" Margin="0,0,8,0"/>
                <Button x:Name="btnRemAV" Grid.Column="2" Content="− ลบ" Style="{StaticResource Btn.Secondary}" Width="60" Height="36"/>
              </Grid>
            </Grid>

            <Grid Style="{StaticResource FieldRow}">
              <Grid.ColumnDefinitions><ColumnDefinition Width="150"/><ColumnDefinition Width="*"/></Grid.ColumnDefinitions>
              <TextBlock Grid.Column="0" Text="วันหมดอายุ Antivirus" Style="{StaticResource FieldLabel}"/>
              <StackPanel Grid.Column="1" Orientation="Horizontal">
                <DatePicker x:Name="dpExpire" Style="{StaticResource Input.DatePicker}" Width="160"/>
                <CheckBox x:Name="cbNoExpiry" Content="ไม่มีวันหมดอายุ (เช่น Windows Defender)" Style="{StaticResource Input.CheckBox}" Margin="16,0,0,0"/>
              </StackPanel>
            </Grid>
          </StackPanel>
        </Border>

        <Border Style="{StaticResource Card}" Margin="0,16,0,0">
          <StackPanel>
            <TextBlock x:Name="lblStatus" Style="{StaticResource Text.Status}"/>
            <TextBlock Text="ตัวอย่างข้อมูลที่จะส่ง:" Style="{StaticResource Text.Caption}" Margin="0,14,0,6"/>
            <Border Background="#F8F9FA" BorderBrush="{StaticResource Brush.Border}" BorderThickness="1" CornerRadius="6" Padding="12">
              <TextBlock x:Name="lblPreview" FontFamily="Consolas" FontSize="12" TextWrapping="Wrap"
                         Foreground="{StaticResource Brush.TextPrimary}"/>
            </Border>
          </StackPanel>
        </Border>

      </StackPanel>
    </ScrollViewer>

    <Border Grid.Row="1" Background="White" BorderBrush="{StaticResource Brush.Border}" BorderThickness="0,1,0,0" Padding="20,14">
      <StackPanel>
        <Grid>
          <Grid.ColumnDefinitions><ColumnDefinition Width="Auto"/><ColumnDefinition Width="*"/></Grid.ColumnDefinitions>
          <StackPanel Grid.Column="0" Orientation="Horizontal">
            <Button x:Name="btnSysSet" Content="ตั้งค่า Windows" Style="{StaticResource Btn.Secondary}" Width="120" Margin="0,0,8,0"/>
            <Button x:Name="btnRefresh" Content="↻ โหลดใหม่" Style="{StaticResource Btn.Secondary}" Width="90"/>
          </StackPanel>
          <StackPanel Grid.Column="1" Orientation="Horizontal" HorizontalAlignment="Right">
            <Button x:Name="btnSubmit" Content="ส่งข้อมูล" Style="{StaticResource Btn.Primary}" Width="150" Margin="0,0,8,0"/>
            <Button x:Name="btnLogout" Content="ออกระบบ" Style="{StaticResource Btn.Secondary}" Width="90" Margin="0,0,8,0"/>
            <Button x:Name="btnClose" Content="ปิด" Style="{StaticResource Btn.Secondary}" Width="70"/>
          </StackPanel>
        </Grid>
        <TextBlock x:Name="lblOwner" Style="{StaticResource Text.Caption}" Margin="0,10,0,0"/>
      </StackPanel>
    </Border>

    <Border Grid.Row="2" Background="{StaticResource Brush.Background}" Padding="16,6">
      <Grid>
        <Grid.ColumnDefinitions><ColumnDefinition Width="Auto"/><ColumnDefinition Width="*"/></Grid.ColumnDefinitions>
        <TextBlock x:Name="lblVersion" Grid.Column="0" Style="{StaticResource Text.Caption}"/>
        <TextBlock x:Name="lblPcStatus" Grid.Column="1" Style="{StaticResource Text.Caption}" HorizontalAlignment="Right"/>
      </Grid>
    </Border>
  </Grid>
</Window>
'@
    $window       = New-DesignedWindow -WindowXaml $xaml
    $window.Title = "IT Asset Sync (v$($script:APP_VERSION))"

    # Clamp initial size to the work area on small screens -- WPF centers
    # correctly on its own, but (unlike centering) does not automatically
    # shrink a Window that's larger than the available desktop.
    $workArea = [System.Windows.SystemParameters]::WorkArea
    $window.Width  = [Math]::Min(680, $workArea.Width  - 40)
    $window.Height = [Math]::Min(820, $workArea.Height - 40)

    $expPcInfo  = $window.FindName('expPcInfo')
    $pcInfoPanel = $window.FindName('pcInfoPanel')
    $cbStock    = $window.FindName('cbStock')
    $cbUser     = $window.FindName('cbUser')
    $cbDept     = $window.FindName('cbDept')
    $cbBranch   = $window.FindName('cbBranch')
    $tbEmail    = $window.FindName('tbEmail')
    $tbPhone    = $window.FindName('tbPhone')
    $tbTelegram = $window.FindName('tbTelegram')
    $cbAV       = $window.FindName('cbAV')
    $btnAddAV   = $window.FindName('btnAddAV')
    $btnRemAV   = $window.FindName('btnRemAV')
    $dpExpire   = $window.FindName('dpExpire')
    $cbNoExpiry = $window.FindName('cbNoExpiry')
    $lblStatus  = $window.FindName('lblStatus')
    $lblPreview = $window.FindName('lblPreview')
    $btnSysSet  = $window.FindName('btnSysSet')
    $btnRefresh = $window.FindName('btnRefresh')
    $btnSubmit  = $window.FindName('btnSubmit')
    $btnLogout  = $window.FindName('btnLogout')
    $btnClose   = $window.FindName('btnClose')
    $lblOwner   = $window.FindName('lblOwner')
    $lblVersion = $window.FindName('lblVersion')
    $lblPcStatus = $window.FindName('lblPcStatus')

    $lblVersion.Text  = "เวอร์ชัน $($script:APP_VERSION)"
    $lblPcStatus.Text = "PC: $($SysInfo.PCName)   |   S/N: $($SysInfo.SerialNumber)"

    $brushLocked   = [System.Windows.Media.SolidColorBrush]::new([System.Windows.Media.Color]::FromRgb(0xEB, 0xEB, 0xEB))
    $brushUnlocked = [System.Windows.Media.Brushes]::White

    function Add-WpfReadOnlyRow {
        param($Target, [string]$Label, [string]$Value)
        $row = New-Object System.Windows.Controls.Grid
        $row.Margin = '0,0,0,10'
        $col1 = New-Object System.Windows.Controls.ColumnDefinition
        $col1.Width = [System.Windows.GridLength]::new(150)
        $col2 = New-Object System.Windows.Controls.ColumnDefinition
        $col2.Width = [System.Windows.GridLength]::new(1, [System.Windows.GridUnitType]::Star)
        [void]$row.ColumnDefinitions.Add($col1)
        [void]$row.ColumnDefinitions.Add($col2)

        $lbl = New-Object System.Windows.Controls.TextBlock
        $lbl.Text = $Label
        $lbl.FontFamily = 'Segoe UI'; $lbl.FontSize = 13
        $lbl.Foreground = [System.Windows.Media.SolidColorBrush]::new([System.Windows.Media.Color]::FromRgb(0x6B, 0x72, 0x80))
        [System.Windows.Controls.Grid]::SetColumn($lbl, 0)
        [void]$row.Children.Add($lbl)

        $val = New-Object System.Windows.Controls.TextBlock
        $val.Text = $Value
        $val.FontFamily = 'Segoe UI'; $val.FontSize = 13
        # Explicit, not inherited -- see the Input.TextBox dark-mode fix in
        # the design system above for why an unset Foreground is a real bug.
        $val.Foreground = [System.Windows.Media.SolidColorBrush]::new([System.Windows.Media.Color]::FromRgb(0x1F, 0x24, 0x30))
        $val.TextWrapping = 'Wrap'
        [System.Windows.Controls.Grid]::SetColumn($val, 1)
        [void]$row.Children.Add($val)

        [void]$Target.Children.Add($row)
    }
    Add-WpfReadOnlyRow $pcInfoPanel 'ชื่อเครื่อง (PC Name)' $SysInfo.PCName
    Add-WpfReadOnlyRow $pcInfoPanel 'เลขเครื่อง (Serial)'   $SysInfo.SerialNumber
    Add-WpfReadOnlyRow $pcInfoPanel 'ยี่ห้อ'                $SysInfo.Brand
    Add-WpfReadOnlyRow $pcInfoPanel 'รุ่น'                  $SysInfo.Model
    Add-WpfReadOnlyRow $pcInfoPanel 'Mainboard'             $SysInfo.Mainboard
    Add-WpfReadOnlyRow $pcInfoPanel 'BIOS'                  $SysInfo.BIOSVersion
    Add-WpfReadOnlyRow $pcInfoPanel 'CPU'                   $SysInfo.CPU
    Add-WpfReadOnlyRow $pcInfoPanel 'CPU Gen'               $SysInfo.CPUGen
    Add-WpfReadOnlyRow $pcInfoPanel 'GPU'                   $SysInfo.GPU
    Add-WpfReadOnlyRow $pcInfoPanel 'RAM'                   $SysInfo.RAM
    Add-WpfReadOnlyRow $pcInfoPanel 'ช่องเสียบ RAM'         $SysInfo.RAMSlots
    Add-WpfReadOnlyRow $pcInfoPanel 'ดิสก์'                 $SysInfo.Storage
    Add-WpfReadOnlyRow $pcInfoPanel 'OS'                    $SysInfo.OS
    Add-WpfReadOnlyRow $pcInfoPanel 'สถานะ Windows'         $SysInfo.WindowsActivation

    if ($script:Existing -and $script:Existing.Email)          { $tbEmail.Text    = [string]$script:Existing.Email }
    if ($script:Existing -and $script:Existing.Phone)           { $tbPhone.Text    = [string]$script:Existing.Phone }
    if ($script:Existing -and $script:Existing.TelegramChatId)  { $tbTelegram.Text = [string]$script:Existing.TelegramChatId }

    if ($script:Existing -and $script:Existing.AVExpireDate) {
        try { $dpExpire.SelectedDate = [DateTime]::Parse([string]$script:Existing.AVExpireDate) }
        catch { $dpExpire.SelectedDate = (Get-Date).AddYears(1) }
    } else {
        $dpExpire.SelectedDate = (Get-Date).AddYears(1)
    }
    $cbNoExpiry.IsChecked = [bool]($script:Existing -and
        $script:Existing.PSObject.Properties['AVExpireDate'] -and
        -not $script:Existing.AVExpireDate)
    $dpExpire.IsEnabled = -not $cbNoExpiry.IsChecked

    function Apply-EmployeeLock {
        param($emp)
        if ($null -eq $emp) {
            $cbDept.IsEnabled      = $false
            $cbBranch.IsEnabled    = $false
            $tbEmail.IsReadOnly    = $true;  $tbEmail.Background    = $brushLocked
            $tbPhone.IsReadOnly    = $true;  $tbPhone.Background    = $brushLocked
            $tbTelegram.IsReadOnly = $true;  $tbTelegram.Background = $brushLocked
            $btnSubmit.IsEnabled   = $false
            return
        }
        $btnSubmit.IsEnabled = (Test-ConfigValid $script:Config)
        $cbDept.IsEnabled      = -not ($emp.department -and $cbDept.Items.Contains([string]$emp.department))
        $cbBranch.IsEnabled    = -not ($emp.branch     -and $cbBranch.Items.Contains([string]$emp.branch))
        $tbEmail.IsReadOnly    = [bool]$emp.email;            $tbEmail.Background    = if ($emp.email)            { $brushLocked } else { $brushUnlocked }
        $tbPhone.IsReadOnly    = [bool]$emp.phone;            $tbPhone.Background    = if ($emp.phone)            { $brushLocked } else { $brushUnlocked }
        $tbTelegram.IsReadOnly = [bool]$emp.telegram_chat_id; $tbTelegram.Background = if ($emp.telegram_chat_id) { $brushLocked } else { $brushUnlocked }
    }

    function Update-Preview {
        $lines = New-Object System.Collections.Generic.List[string]
        if ($cbStock.IsChecked) {
            $lines.Add('Mode: 📦 Stock (เก็บไว้ ไม่ผูกกับ user)')
        } else {
            $u  = $cbUser.Text.Trim()
            $d  = if ($cbDept.SelectedItem)   { [string]$cbDept.SelectedItem }   else { '—' }
            $br = if ($cbBranch.SelectedItem) { [string]$cbBranch.SelectedItem } else { '—' }
            $em = $tbEmail.Text.Trim(); if (-not $em) { $em = '—' }
            $tg = $tbTelegram.Text.Trim(); if (-not $tg) { $tg = '—' }
            $av = if ($cbAV.SelectedItem) { [string]$cbAV.SelectedItem } else { '—' }
            # $dpExpire.SelectedDate is a Nullable<DateTime> property, but .NET
            # boxes a Nullable<T> with HasValue=true as a plain boxed T -- so
            # PowerShell sees a bare [DateTime] here, not something with a
            # .Value member (confirmed by testing; ".Value" on it silently
            # reads back $null, and ".ToString(...)" on THAT throws "You
            # cannot call a method on a null-valued expression"). Use the
            # DateTime directly, no ".Value".
            $avExpiryText = if ($cbNoExpiry.IsChecked) { 'ไม่มีวันหมดอายุ' } elseif ($dpExpire.SelectedDate) { $dpExpire.SelectedDate.ToString('dd/MM/yyyy') } else { '—' }
            $lines.Add("User: $u   |   Dept: $d   |   Branch: $br")
            $lines.Add("Email: $em   |   Telegram: $tg")
            $lines.Add("AV: $av  หมดอายุ $avExpiryText")
        }
        $lines.Add("PC: $($SysInfo.PCName)   |   S/N: $($SysInfo.SerialNumber)")
        $lblPreview.Text = ($lines -join "`n")
    }

    # Employee name type-ahead: mirrors the old WinForms
    # AutoCompleteMode.SuggestAppend behavior manually, since an editable
    # WPF ComboBox has no built-in equivalent. TextChanged on an editable
    # ComboBox bubbles up from its internal PART_EditableTextBox (confirmed
    # by testing), so a plain AddHandler on the ComboBox itself catches it.
    $script:userAutoUpdating = $false
    $userTextChangedHandler = [System.Windows.Controls.TextChangedEventHandler]{
        if ($script:userAutoUpdating) { return }
        $current = $cbUser.Text
        if ($current -and $script:Options -and $script:Options.PSObject.Properties['employees'] -and $script:Options.employees) {
            $match = $script:Options.employees | Where-Object { $_.name.ToString().ToLower().StartsWith($current.ToLower()) } | Select-Object -First 1
            if ($match -and $match.name.ToString().Length -gt $current.Length) {
                $script:userAutoUpdating = $true
                $cbUser.Text = [string]$match.name
                $editBox = $cbUser.Template.FindName('PART_EditableTextBox', $cbUser)
                if ($editBox) {
                    $editBox.SelectionStart  = $current.Length
                    $editBox.SelectionLength = ($match.name.ToString().Length - $current.Length)
                }
                $script:userAutoUpdating = $false
            }
        }
    }
    $cbUser.AddHandler([System.Windows.Controls.Primitives.TextBoxBase]::TextChangedEvent, $userTextChangedHandler)

    # Match $cbUser's current text against the known employee list and
    # auto-fill/lock fields accordingly. Called from both SelectionChanged
    # (dropdown click/keyboard pick) and LostFocus (tech typed the full name
    # via the type-ahead above and tabbed/clicked away without formally
    # invoking the dropdown) -- an editable combo only fires SelectionChanged
    # for the former, so relying on it alone would leave $script:SelectedEmp
    # (and therefore Apply-EmployeeLock / the submit-button gate) stale for
    # the very common "type the name, hit Tab" flow.
    function Sync-SelectedEmployee {
        $selectedName = $cbUser.Text
        if (-not $selectedName -or -not $script:Options) {
            $script:SelectedEmp = $null
            Apply-EmployeeLock $null
            Update-Preview; return
        }
        $emp = $null
        if ($script:Options.PSObject.Properties['employees'] -and $script:Options.employees) {
            $emp = $script:Options.employees | Where-Object { $_.name -eq $selectedName } | Select-Object -First 1
        }
        $script:SelectedEmp = $emp
        if ($emp) {
            # Always overwrite (clearing when the matched employee has no value on
            # file) -- otherwise a stale value left over from this machine's
            # previous owner (pre-filled from $script:Existing) or from switching
            # the dropdown mid-session survives into the payload. That stray
            # TelegramChatId/Email then matches a DIFFERENT employee row server-side
            # (_resolve_employee matches telegram/email before name+department) and
            # silently renames it, which looks like a duplicate employee appearing.
            if ($emp.department -and $cbDept.Items.Contains([string]$emp.department)) {
                $cbDept.SelectedItem = [string]$emp.department
            } else {
                $cbDept.SelectedIndex = -1
            }
            if ($emp.branch -and $cbBranch.Items.Contains([string]$emp.branch)) {
                $cbBranch.SelectedItem = [string]$emp.branch
            } else {
                $cbBranch.SelectedIndex = -1
            }
            $tbEmail.Text    = if ($emp.email)            { [string]$emp.email }            else { '' }
            $tbPhone.Text    = if ($emp.phone)            { [string]$emp.phone }            else { '' }
            $tbTelegram.Text = if ($emp.telegram_chat_id) { [string]$emp.telegram_chat_id } else { '' }
        }
        Apply-EmployeeLock $emp
        Update-Preview
    }
    $cbUser.Add_SelectionChanged({ Sync-SelectedEmployee })
    $cbUser.Add_LostFocus({ Sync-SelectedEmployee })

    # Wire preview updates to every input that contributes to the payload.
    $cbUser.AddHandler([System.Windows.Controls.Primitives.TextBoxBase]::TextChangedEvent, [System.Windows.Controls.TextChangedEventHandler]{ Update-Preview })
    $cbDept.Add_SelectionChanged({ Update-Preview })
    $cbBranch.Add_SelectionChanged({ Update-Preview })
    # Email: '@' auto-appends the configured default domain (unchanged from
    # before), plus a suggest-append against past emails from the server --
    # same manual type-ahead approach as $cbUser above, since WPF's TextBox
    # has no built-in AutoCompleteMode.SuggestAppend equivalent either.
    $script:emailSuggestions = [System.Collections.Generic.List[string]]::new()
    $script:lastEmailText = $tbEmail.Text
    $script:emailUpdating = $false
    $tbEmail.Add_TextChanged({
        if ($script:emailUpdating) { Update-Preview; return }
        $current = $tbEmail.Text
        $prev    = $script:lastEmailText
        $justTypedAt = $current.EndsWith('@') -and -not $prev.EndsWith('@') -and ($current.Length -gt $prev.Length)
        if ($justTypedAt) {
            $domain = Get-ConfigDomain
            if ($domain) {
                $script:emailUpdating = $true
                $tbEmail.Text = $current + $domain
                $tbEmail.SelectionStart  = $current.Length
                $tbEmail.SelectionLength = $domain.Length
                $script:emailUpdating = $false
            }
        } elseif ($current -and $current.Length -gt $prev.Length) {
            $match = $script:emailSuggestions | Where-Object { $_.ToLower().StartsWith($current.ToLower()) } | Select-Object -First 1
            if ($match -and $match.Length -gt $current.Length) {
                $script:emailUpdating = $true
                $tbEmail.Text = $match
                $tbEmail.SelectionStart  = $current.Length
                $tbEmail.SelectionLength = ($match.Length - $current.Length)
                $script:emailUpdating = $false
            }
        }
        $script:lastEmailText = $tbEmail.Text
        Update-Preview
    })
    $tbTelegram.Add_TextChanged({ Update-Preview })
    $cbAV.Add_SelectionChanged({ Update-Preview })
    $dpExpire.Add_SelectedDateChanged({ Update-Preview })
    $cbStock.Add_Checked({ Update-Preview })
    $cbStock.Add_Unchecked({ Update-Preview })

    $cbNoExpiry.Add_Checked({ $dpExpire.IsEnabled = -not $cbNoExpiry.IsChecked; Update-Preview })
    $cbNoExpiry.Add_Unchecked({ $dpExpire.IsEnabled = -not $cbNoExpiry.IsChecked; Update-Preview })

    # --- Populate dropdowns + update UI state based on config validity ---
    function Update-FormState {
        $cbUser.Items.Clear()
        $cbDept.Items.Clear()
        $cbBranch.Items.Clear()
        $cbAV.Items.Clear()
        $script:emailSuggestions.Clear()

        if ($script:Options) {
            if ($script:Options.PSObject.Properties['employees'] -and $script:Options.employees) {
                foreach ($e in $script:Options.employees) { [void]$cbUser.Items.Add([string]$e.name) }
            }
            $wantUser = if ($script:Existing -and $script:Existing.User) { [string]$script:Existing.User } else { $SysInfo.CurrentUser }
            if ($wantUser -and $cbUser.Items.Contains($wantUser)) { $cbUser.SelectedItem = $wantUser }
            foreach ($d in $script:Options.departments) { [void]$cbDept.Items.Add([string]$d) }
            if ($script:Options.PSObject.Properties['branches'] -and $script:Options.branches) {
                foreach ($b in $script:Options.branches) { [void]$cbBranch.Items.Add([string]$b) }
            }
            foreach ($a in $script:Options.antiviruses) { [void]$cbAV.Items.Add([string]$a) }
            if ($script:Options.PSObject.Properties['emails'] -and $script:Options.emails) {
                foreach ($e in $script:Options.emails) { $script:emailSuggestions.Add([string]$e) }
            }
        }

        if ($script:Existing -and $script:Existing.Department -and $cbDept.Items.Contains([string]$script:Existing.Department)) {
            $cbDept.SelectedItem = [string]$script:Existing.Department
        } elseif ($cbDept.Items.Count -gt 0) { $cbDept.SelectedIndex = 0 }

        if ($script:Existing -and $script:Existing.Branch -and $cbBranch.Items.Contains([string]$script:Existing.Branch)) {
            $cbBranch.SelectedItem = [string]$script:Existing.Branch
        } elseif ($cbBranch.Items.Count -gt 0) { $cbBranch.SelectedIndex = 0 }

        if ($script:Existing -and $script:Existing.Antivirus -and $cbAV.Items.Contains([string]$script:Existing.Antivirus)) {
            $cbAV.SelectedItem = [string]$script:Existing.Antivirus
        } elseif ($cbAV.Items.Count -gt 0) { $cbAV.SelectedIndex = 0 }

        # Add / Del go through the server, so they need a valid config and a
        # reachable backend.
        $serverReady = (Test-ConfigValid $script:Config) -and $script:Options
        $btnSubmit.IsEnabled = (Test-ConfigValid $script:Config)
        $btnAddAV.IsEnabled  = $serverReady
        $btnRemAV.IsEnabled  = $serverReady

        if (Test-ConfigValid $script:Config) {
            if ($script:Options) {
                $stamp = (Get-Date).ToString('HH:mm:ss')
                $lblStatus.Text = "✓ ข้อมูลล่าสุดจาก server เมื่อ $stamp"
                $lblStatus.Foreground = [System.Windows.Media.SolidColorBrush]::new([System.Windows.Media.Color]::FromRgb(0x16, 0xA3, 0x4A))
            } else {
                $lblStatus.Text = 'เชื่อมต่อเซิร์ฟเวอร์ไม่ได้ — ตรวจสอบเครือข่ายและการตั้งค่า'
                $lblStatus.Foreground = [System.Windows.Media.Brushes]::Firebrick
            }
        } else {
            $issues = @()
            if (-not $script:Config -or [string]::IsNullOrWhiteSpace($script:Config.webAppUrl)) { $issues += 'URL ว่าง' }
            if (-not $script:Config -or [string]::IsNullOrWhiteSpace($script:Config.token))     { $issues += 'Token ว่าง' }
            $lblStatus.Text = 'การตั้งค่าไม่ครบ: ' + ($issues -join ', ') + ' — โปรดติดต่อฝ่าย IT'
            $lblStatus.Foreground = [System.Windows.Media.Brushes]::Firebrick
        }
        Apply-EmployeeLock $script:SelectedEmp

        # If the backend already has an owner for this serial, lock the entire
        # user section — only admin can free the machine (via web dashboard).
        if ($script:Existing -and -not [string]::IsNullOrWhiteSpace($script:Existing.User)) {
            $cbUser.IsEnabled      = $false
            $cbDept.IsEnabled      = $false
            $cbBranch.IsEnabled    = $false
            $tbEmail.IsReadOnly    = $true;  $tbEmail.Background    = $brushLocked
            $tbPhone.IsReadOnly    = $true;  $tbPhone.Background    = $brushLocked
            $tbTelegram.IsReadOnly = $true;  $tbTelegram.Background = $brushLocked
            $cbAV.IsEnabled        = $false
            $btnAddAV.IsEnabled    = $false
            $btnRemAV.IsEnabled    = $false
            $dpExpire.IsEnabled    = $false
            $cbNoExpiry.IsEnabled  = $false
            $cbStock.IsEnabled     = $false
            $btnSubmit.IsEnabled   = $false
            $lblStatus.Text        = "เครื่องนี้ลงทะเบียนไว้กับ: $($script:Existing.User) — ติดต่อแอดมินเพื่อแก้ไข"
            $lblStatus.Foreground  = [System.Windows.Media.SolidColorBrush]::new([System.Windows.Media.Color]::FromRgb(0xA0, 0x50, 0x00))
            $lblOwner.Text         = "เครื่องนี้ลงทะเบียนไว้กับ: $($script:Existing.User) — ติดต่อแอดมินเพื่อแก้ไข"
        }
    }
    Update-FormState
    Update-Preview

    # --- Button handlers ---
    $btnAddAV.Add_Click({
        if (-not (Test-ConfigValid $script:Config)) { return }
        $newName = [Microsoft.VisualBasic.Interaction]::InputBox('ใส่ชื่อ Anti Virus ใหม่:', 'Add Anti Virus', '')
        if (-not $newName) { return }
        $name = $newName.Trim()
        if (-not $name) { return }
        try {
            $r = Invoke-WebApp -Method POST -Action 'addAntivirus' -Body @{ name = $name }
            if (-not $r.ok) {
                [System.Windows.Forms.MessageBox]::Show("เพิ่มไม่ได้: $($r.error)", 'Error', 'OK', 'Error') | Out-Null
                return
            }
            Sync-FromServer | Out-Null
            Update-FormState
            $match = $cbAV.Items | Where-Object { $_.ToString().ToLower() -eq $r.name.ToString().ToLower() } | Select-Object -First 1
            if ($match) { $cbAV.SelectedItem = $match }
        } catch {
            [System.Windows.Forms.MessageBox]::Show("เชื่อมต่อไม่ได้: $($_.Exception.Message)", 'ผิดพลาด', 'OK', 'Error') | Out-Null
        }
    })

    $btnRemAV.Add_Click({
        if (-not (Test-ConfigValid $script:Config)) { return }
        $sel = [string]$cbAV.SelectedItem
        if (-not $sel) { return }
        $ans = [System.Windows.Forms.MessageBox]::Show(
            "ลบ '$sel' จาก server?`n(จะหายจากทุกเครื่องที่ดึงรายการนี้)",
            'ยืนยันการลบ', 'YesNo', 'Question')
        if ($ans -ne [System.Windows.Forms.DialogResult]::Yes) { return }
        try {
            $r = Invoke-WebApp -Method POST -Action 'removeAntivirus' -Body @{ name = $sel }
            if (-not $r.ok) {
                [System.Windows.Forms.MessageBox]::Show("ลบไม่ได้: $($r.error)", 'Error', 'OK', 'Error') | Out-Null
                return
            }
            Sync-FromServer | Out-Null
            Update-FormState
        } catch {
            [System.Windows.Forms.MessageBox]::Show("เชื่อมต่อไม่ได้: $($_.Exception.Message)", 'ผิดพลาด', 'OK', 'Error') | Out-Null
        }
    })

    # Stock checkbox: when ticked, disable the User/Department/Email/Phone
    # /AV fields and submit StockOnly=true so the server keeps the asset
    # unassigned with status=Available.
    $stockToggleHandler = {
        $userMode = -not $cbStock.IsChecked
        $serverReady = $userMode -and (Test-ConfigValid $script:Config) -and $script:Options
        $cbUser.IsEnabled = $userMode
        if (-not $userMode) {
            $cbDept.IsEnabled      = $false
            $cbBranch.IsEnabled    = $false
            $tbEmail.IsReadOnly    = $true
            $tbPhone.IsReadOnly    = $true
            $tbTelegram.IsReadOnly = $true
            $btnSubmit.IsEnabled   = (Test-ConfigValid $script:Config)
        } else {
            Apply-EmployeeLock $script:SelectedEmp
        }
        $cbAV.IsEnabled     = $userMode
        $btnAddAV.IsEnabled = $serverReady
        $btnRemAV.IsEnabled = $serverReady
        $cbNoExpiry.IsEnabled = $userMode
        $dpExpire.IsEnabled = $userMode -and (-not $cbNoExpiry.IsChecked)
    }
    $cbStock.Add_Checked($stockToggleHandler)
    $cbStock.Add_Unchecked($stockToggleHandler)

    $btnSubmit.Add_Click({
        if (-not (Test-ConfigValid $script:Config)) {
            [System.Windows.Forms.MessageBox]::Show('โปรแกรมไม่ได้ build ด้วย config ที่ถูกต้อง — โปรดติดต่อฝ่าย IT', 'Not configured', 'OK', 'Warning') | Out-Null
            return
        }
        $stockMode = [bool]$cbStock.IsChecked
        if (-not $stockMode) {
            # $script:SelectedEmp (not $cbUser.SelectedItem) -- with the combo
            # editable, SelectedItem only reflects an explicit dropdown pick,
            # not "typed the exact name and tabbed away", which
            # Sync-SelectedEmployee already resolves into $script:SelectedEmp.
            if (-not $script:SelectedEmp) {
                [System.Windows.Forms.MessageBox]::Show('กรุณาเลือกชื่อเจ้าของเครื่องจากรายการ (หรือติ๊ก "เก็บเป็นสต็อก")', 'ตรวจสอบข้อมูล', 'OK', 'Warning') | Out-Null; return
            }
            if (-not $cbDept.SelectedItem) {
                [System.Windows.Forms.MessageBox]::Show('กรุณาเลือกแผนก (หรือกดเพิ่มใหม่)', 'ตรวจสอบข้อมูล', 'OK', 'Warning') | Out-Null; return
            }
            if (-not $cbAV.SelectedItem) {
                [System.Windows.Forms.MessageBox]::Show('กรุณาเลือกโปรแกรมป้องกันไวรัส (หรือกดเพิ่มใหม่)', 'ตรวจสอบข้อมูล', 'OK', 'Warning') | Out-Null; return
            }
        }

        $btnSubmit.IsEnabled = $false; $btnSubmit.Content = 'กำลังส่ง...'
        try {
            $payload = @{
                SerialNumber      = $SysInfo.SerialNumber
                PCName            = $SysInfo.PCName
                Brand             = $SysInfo.Brand
                Model             = $SysInfo.Model
                Mainboard         = $SysInfo.Mainboard
                BIOSVersion       = $SysInfo.BIOSVersion
                CPU               = $SysInfo.CPU
                CPUGen            = $SysInfo.CPUGen
                GPU               = $SysInfo.GPU
                RAM               = $SysInfo.RAM
                RAMSlots          = $SysInfo.RAMSlots
                Storage           = $SysInfo.Storage
                OS                = $SysInfo.OS
                OSBuild           = $SysInfo.OSBuild
                WindowsActivation = $SysInfo.WindowsActivation
                MacAddress        = $SysInfo.MacAddress
                LastSync          = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
                StockOnly         = $stockMode
            }
            if (-not $stockMode) {
                $payload['User']           = $cbUser.Text.Trim()
                $payload['Department']     = [string]$cbDept.SelectedItem
                $payload['Branch']         = [string]$cbBranch.SelectedItem
                $payload['Email']          = $tbEmail.Text.Trim()
                $payload['Phone']          = $tbPhone.Text.Trim()
                # Telegram ID — server uses it to link the Employee row to a
                # bot conversation (so reporter gets push notifications).
                # Either Email OR TelegramChatId is sufficient to identify a
                # known employee; both empty = create new row.
                $payload['TelegramChatId'] = $tbTelegram.Text.Trim()
                $payload['Antivirus']      = [string]$cbAV.SelectedItem
                $payload['AVExpireDate']   = if ($cbNoExpiry.IsChecked -or -not $dpExpire.SelectedDate) { '' } else { $dpExpire.SelectedDate.ToString('yyyy-MM-dd') }
            }
            $r = Invoke-WebApp -Method POST -Action 'submit' -Body @{ data = $payload }
            if ($r.ok) {
                $msg = if ($r.action -eq 'updated') { 'อัปเดตข้อมูลเครื่องเดิมเรียบร้อย' } else { 'เพิ่มเครื่องใหม่เรียบร้อย' }
                [System.Windows.Forms.MessageBox]::Show($msg, 'ส่งข้อมูลสำเร็จ', 'OK', 'Information') | Out-Null
            } else {
                # Prefer the Thai-friendly message field when the backend supplies
                # one (e.g. ownership_conflict). Fall back to the error code so
                # legacy validation errors ("Missing SerialNumber") still show.
                $errText = if ($r.message) { [string]$r.message } else { "Submit failed: $($r.error)" }
                $title = if ($r.error -eq 'ownership_conflict') { 'ส่งข้อมูลไม่ได้ — มีเจ้าของอยู่แล้ว' } else { 'Error' }
                [System.Windows.Forms.MessageBox]::Show($errText, $title, 'OK', 'Warning') | Out-Null
            }
        } catch {
            [System.Windows.Forms.MessageBox]::Show("เชื่อมต่อไม่ได้: $($_.Exception.Message)", 'ผิดพลาด', 'OK', 'Error') | Out-Null
        }
        $btnSubmit.IsEnabled = $true; $btnSubmit.Content = 'ส่งข้อมูล'
    })

    # Disable the button for the button's own click for the whole time the
    # dialog is open, not just rely on ShowDialog()'s modality -- building
    # the dialog (Get-DOMode/Get-AllTimeZones/Get-LocalAccountsList/etc, all
    # real system I/O) takes real, non-instant time BEFORE ShowDialog() is
    # ever reached, and nothing blocks this button during that window. A
    # double-click in that gap would fire Show-SystemSettingsDialog a
    # second time, building a second, entirely separate dialog instance
    # (own $batchState, own controls) that could end up overlapping the
    # first almost exactly (both center on the same parent) -- easy to
    # mistake for "one window" while two independent Apply flows are
    # actually live at once. finally guarantees re-enable even if the
    # dialog throws before ever showing.
    $btnSysSet.Add_Click({
        $btnSysSet.IsEnabled = $false
        try {
            Show-SystemSettingsDialog
        } finally {
            $btnSysSet.IsEnabled = $true
        }
    })

    $btnRefresh.Add_Click({
        $oldText = $btnRefresh.Content
        $btnRefresh.IsEnabled = $false; $btnRefresh.Content = '…'
        $lblStatus.Text = 'กำลังโหลดข้อมูลล่าสุดจาก server…'
        $lblStatus.Foreground = [System.Windows.Media.Brushes]::Gray
        $window.Dispatcher.Invoke([action]{}, [System.Windows.Threading.DispatcherPriority]::Render)
        Sync-FromServer | Out-Null
        Update-FormState
        Update-Preview
        $btnRefresh.Content = $oldText; $btnRefresh.IsEnabled = $true
    })

    $btnLogout.Add_Click({
        Clear-Session
        $script:LogoutRequested = $true
        $window.Close()
    })

    $btnClose.Add_Click({ $window.Close() })

    [void]$window.ShowDialog()
}

# === System Settings (admin features) ======================================
# A curated set of Windows admin settings the IT team commonly wants to push
# from a single tool. Each helper has a Get-* (read current value, no admin)
# and a Set-* (apply, usually needs admin). Show-SystemSettingsDialog wraps
# them into a Form: it always displays the *current* value first, then
# disables admin-only buttons when the process isn't elevated and offers a
# "Restart as Administrator" button.

function Test-IsElevated {
    try {
        $id = [Security.Principal.WindowsIdentity]::GetCurrent()
        return (New-Object Security.Principal.WindowsPrincipal($id)).IsInRole(
            [Security.Principal.WindowsBuiltInRole]::Administrator)
    } catch { return $false }
}

function Restart-Elevated {
    # Re-launch the same script (or compiled .exe) under UAC.
    try {
        if ($PSCommandPath -and (Test-Path $PSCommandPath)) {
            Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList @(
                '-NoProfile','-ExecutionPolicy','Bypass','-File',"`"$PSCommandPath`""
            ) | Out-Null
        } else {
            $exe = [System.Diagnostics.Process]::GetCurrentProcess().MainModule.FileName
            Start-Process -FilePath $exe -Verb RunAs | Out-Null
        }
        [Environment]::Exit(0)
    } catch {
        [System.Windows.Forms.MessageBox]::Show(
            "ไม่สามารถยกระดับเป็น Administrator: $($_.Exception.Message)",
            'Elevation failed', 'OK', 'Error') | Out-Null
    }
}

# --- Delivery Optimization (Allow downloads from other devices) ------------
# DownloadMode values per Microsoft docs:
#   0  HTTP only (Off)
#   1  HTTP + LAN
#   2  HTTP + Group
#   3  HTTP + Internet + LAN  (the Settings UI calls this "Internet & LAN")
#  99  Simple
# 100  Bypass
$script:DOModeLabels = [ordered]@{
    0   = 'ปิด (HTTP only)'
    1   = 'อุปกรณ์ใน LAN'
    2   = 'Group only'
    3   = 'LAN + Internet'
    99  = 'Simple'
    100 = 'Bypass'
}

function Get-DOMode {
    try {
        return [int](Get-DOConfig -ErrorAction Stop).DownloadMode
    } catch {
        foreach ($path in @(
            'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\DeliveryOptimization\Settings',
            'HKLM:\SOFTWARE\Policies\Microsoft\Windows\DeliveryOptimization'
        )) {
            try {
                $p = Get-ItemProperty $path -ErrorAction Stop
                foreach ($n in 'DownloadMode','DODownloadMode') {
                    if ($p.PSObject.Properties.Match($n).Count -gt 0) {
                        return [int]$p.$n
                    }
                }
            } catch {}
        }
        return -1
    }
}

function Start-DOModeJob {
    # `Set-DODownloadMode` (Invoke-CimMethod under the hood) hangs
    # indefinitely -- no error, no UI update, whole dialog frozen -- when
    # called directly on this dialog's STA UI thread; confirmed in the
    # field (a background job running the identical CIM call from a plain
    # console process completes in well under a second, ruling out "the
    # WMI provider itself is slow"). Same class of apartment conflict as
    # item 4's DISM/RPC_E_CHANGED_MODE -- the CIM client needs message-pump
    # reentrancy this thread can't give it while blocked inside a
    # synchronous call. Isolated on a fresh MTA Runspace and started via
    # BeginInvoke (not a blocking Invoke), same architecture as
    # Start-LanguagePackJob/Start-WingetJob, with a hard 10s cutoff so a
    # hang there can never freeze the dialog again -- it surfaces as a
    # normal, reported timeout instead.
    #
    # -ModeName is the DeliveryOptimization module's own name parameter
    # (CdnOnly/Lan/Internet), not our internal int code. -OnComplete
    # receives one argument: @{ Success = [bool]; Error = [string] }.
    # ProgressBar/StatusLabel are WPF controls (Show-SystemSettingsDialog is
    # WPF now) -- polling uses DispatcherTimer, not
    # System.Windows.Forms.Timer, so it ticks on the same Dispatcher the
    # WPF window's own message pump runs on. The Runspace/BeginInvoke half
    # below is UI-framework-agnostic and unchanged from the WinForms version.
    param(
        [string]$ModeName,
        [System.Windows.Controls.ProgressBar]$ProgressBar,
        [System.Windows.Controls.TextBlock]$StatusLabel,
        [scriptblock]$OnComplete
    )
    $StatusLabel.Text = 'ข้อ 2) กำลังตั้งค่า Delivery Optimization...'
    $ProgressBar.IsIndeterminate = $false
    $ProgressBar.Value = 2

    $rs = [runspacefactory]::CreateRunspace()
    $rs.ApartmentState = [System.Threading.ApartmentState]::MTA
    $rs.Open()
    $ps = [powershell]::Create()
    $ps.Runspace = $rs
    [void]$ps.AddScript({
        param($ModeName)
        $result = @{ Success = $false; Error = $null }
        try {
            Set-DODownloadMode -downloadMode $ModeName -ErrorAction Stop
            $result.Success = $true
        } catch {
            $result.Error = $_.Exception.Message
        }
        return $result
    })
    [void]$ps.AddArgument($ModeName)
    $handle = $ps.BeginInvoke()

    $jobHandle = [pscustomobject]@{ IsDone = $false }
    $intervalMs = 300
    $timer = New-Object System.Windows.Threading.DispatcherTimer
    $timer.Interval = [TimeSpan]::FromMilliseconds($intervalMs)
    $elapsedMs = 0
    $timeoutMs = 10000
    $tick = {
        $elapsedMs += $intervalMs
        if (-not $handle.IsCompleted -and $elapsedMs -lt $timeoutMs) {
            if ($ProgressBar.Value -lt 90) { $ProgressBar.Value += 8 }
            return
        }
        $timer.Stop()
        if ($handle.IsCompleted) {
            $out = $null
            try { $out = $ps.EndInvoke($handle) } catch {}
            $res = if ($out -and $out.Count -gt 0) { $out[0] } else { @{ Success = $false; Error = 'ไม่ทราบสาเหตุ' } }
        } else {
            # Hit the 10s hard cutoff -- stop the pipeline rather than
            # leaving it running unattended in the background, and report
            # a timeout instead of hanging forever.
            try { $ps.Stop() } catch {}
            $res = @{ Success = $false; Error = 'หมดเวลารอ (10 วิ)' }
        }
        $ps.Dispose(); $rs.Close()
        $jobHandle.IsDone = $true
        $ProgressBar.Value = 100
        $StatusLabel.Text = if ($res.Success) { 'ข้อ 2) ตั้งค่า Delivery Optimization สำเร็จ' } else { 'ข้อ 2) ตั้งค่า Delivery Optimization ล้มเหลว' }
        & $OnComplete $res
    }.GetNewClosure()
    $timer.Add_Tick($tick)
    $timer.Start()

    $cleanup = {
        try { $ps.Stop() } catch {}
        try { $ps.Dispose() } catch {}
        try { $rs.Close() } catch {}
        try { $timer.Stop() } catch {}
    }.GetNewClosure()
    Add-Member -InputObject $jobHandle -MemberType NoteProperty -Name Cleanup -Value $cleanup
    return $jobHandle
}

# --- System locale (Language for non-Unicode programs) ---------------------
function Get-SystemLocaleName { return (Get-WinSystemLocale).Name }
function Set-SystemLocaleName { param([string]$Tag) Set-WinSystemLocale -SystemLocale $Tag -ErrorAction Stop }

# --- Display language ------------------------------------------------------
function Get-DisplayLanguageTag {
    $o = Get-WinUILanguageOverride
    if ($o -and $o.Name) { return $o.Name }
    $list = Get-WinUserLanguageList
    if ($list -and $list.Count -gt 0) { return $list[0].LanguageTag }
    return (Get-Culture).Name
}

function Get-LanguageListTags {
    return @(Get-WinUserLanguageList | ForEach-Object { $_.LanguageTag })
}

function Test-LanguagePackInstalled {
    param([string]$Tag)
    # LanguagePackManagement's own status cmdlet is the most direct source
    # of truth when it exists (Windows 11 / Server 2022+).
    if (Get-Command Get-InstalledLanguage -ErrorAction SilentlyContinue) {
        try {
            return [bool](Get-InstalledLanguage -ErrorAction Stop | Where-Object { $_.LanguageId -eq $Tag })
        } catch {}
    }
    # DISM capability state is the fallback -- works even if the
    # LanguagePackManagement module is missing/broken on this build.
    try {
        return [bool](Get-WindowsCapability -Online -ErrorAction Stop |
            Where-Object { $_.Name -like "Language.Basic~~~$Tag~*" -and $_.State -eq 'Installed' })
    } catch { return $false }
}

function Start-LanguagePackJob {
    # Async version of the old (removed) Add-LanguageAndDisplay --
    # Install-Language + its verification poll are the same DISM-based
    # work described above, still isolated on a fresh MTA Runspace to
    # avoid RPC_E_CHANGED_MODE, but now started via BeginInvoke (not a
    # blocking Invoke) so the main UI thread's message loop keeps running
    # while it downloads/installs -- Timer ticks, mouse wheel, moving the
    # window, and the simulated progress bar fill all keep working, same
    # architecture as Start-WingetJob. Converted to async after a real
    # report of the whole dialog freezing solid (no visible feedback at
    # all) for as long as the actual language pack download took.
    #
    # -OnComplete receives one argument: @{ Success = [bool]; Error =
    # [string] }. Adding to the Windows Display Language list itself
    # (Get/Set-WinUserLanguageList) is NOT part of this job -- that's a
    # fast, STA-only call the caller should still do inline before
    # starting this job; only the slow DISM-touching part is async here.
    # ProgressBar/StatusLabel are WPF controls; polling uses
    # DispatcherTimer (see Start-DOModeJob for why).
    param(
        [string]$Tag,
        [System.Windows.Controls.ProgressBar]$ProgressBar,
        [System.Windows.Controls.TextBlock]$StatusLabel,
        [scriptblock]$OnComplete
    )
    $StatusLabel.Text = "ข้อ 4) กำลังติดตั้งแพ็คภาษา $Tag ... (อาจใช้เวลาหลายนาทีถ้าต้องดาวน์โหลด)"
    $ProgressBar.IsIndeterminate = $false
    $ProgressBar.Value = 2

    $rs = [runspacefactory]::CreateRunspace()
    $rs.ApartmentState = [System.Threading.ApartmentState]::MTA
    $rs.Open()
    $ps = [powershell]::Create()
    $ps.Runspace = $rs
    # Test-LanguagePackInstalled must be re-declared inside this Runspace
    # -- it has no visibility into functions defined in the caller's
    # scope (same reasoning documented previously for the sync version).
    [void]$ps.AddScript("function Test-LanguagePackInstalled { ${function:Test-LanguagePackInstalled} }")
    [void]$ps.AddScript({
        param($Tag)
        $result = @{ Success = $false; Error = $null }
        try {
            if (-not (Get-Command Install-Language -ErrorAction SilentlyContinue)) {
                $result.Error = 'เครื่องนี้ไม่รองรับการติดตั้งแพ็คภาษาอัตโนมัติ (ต้องใช้ Windows 11 ขึ้นไป)'
                return $result
            }
            # Install-Language blocks (on THIS background thread, not the
            # UI thread) until the pack finishes downloading/installing
            # or throws -- do NOT wrap this in a swallowing try/catch
            # beyond capturing the message for $result.Error; a real
            # failure must be reported, not silently swallowed.
            Install-Language -Language $Tag -CopyToSettings:$true -ErrorAction Stop | Out-Null
        } catch {
            $result.Error = $_.Exception.Message
            return $result
        }
        # Belt-and-braces: on some builds the servicing stack finishes
        # committing the capability a few seconds after Install-Language
        # returns, so poll briefly rather than trusting the cmdlet's
        # return value alone.
        $deadline = [DateTime]::Now.AddSeconds(90)
        while (-not (Test-LanguagePackInstalled -Tag $Tag) -and [DateTime]::Now -lt $deadline) {
            Start-Sleep -Seconds 2
        }
        $result.Success = [bool](Test-LanguagePackInstalled -Tag $Tag)
        if (-not $result.Success -and -not $result.Error) {
            $result.Error = 'ตรวจสอบหลังติดตั้งแล้วไม่พบว่าติดตั้งจริง'
        }
        return $result
    })
    [void]$ps.AddArgument($Tag)
    $handle = $ps.BeginInvoke()

    $jobHandle = [pscustomobject]@{ IsDone = $false }
    $timer = New-Object System.Windows.Threading.DispatcherTimer
    $timer.Interval = [TimeSpan]::FromMilliseconds(400)
    $tick = {
        if (-not $handle.IsCompleted) {
            # Simulated fill -- there is no real percentage available
            # from Install-Language, so this just creeps toward 90% over
            # roughly 30-40s and holds there (never claiming "done" on
            # its own) until the job actually finishes, at which point it
            # jumps to 100.
            if ($ProgressBar.Value -lt 90) { $ProgressBar.Value += 1 }
            return
        }
        $timer.Stop()
        $out = $null
        try { $out = $ps.EndInvoke($handle) } catch {}
        $ps.Dispose(); $rs.Close()
        $jobHandle.IsDone = $true
        $ProgressBar.Value = 100
        $res = if ($out -and $out.Count -gt 0) { $out[0] } else { @{ Success = $false; Error = 'ไม่ทราบสาเหตุ' } }
        $StatusLabel.Text = if ($res.Success) { 'ข้อ 4) ติดตั้งแพ็คภาษาสำเร็จ' } else { 'ข้อ 4) ติดตั้งแพ็คภาษาล้มเหลว' }
        & $OnComplete $res
    }.GetNewClosure()
    $timer.Add_Tick($tick)
    $timer.Start()

    $cleanup = {
        try { $timer.Stop() } catch {}
        try { $ps.Stop() } catch {}
        try { $ps.Dispose() } catch {}
        try { $rs.Close() } catch {}
    }.GetNewClosure()
    Add-Member -InputObject $jobHandle -MemberType NoteProperty -Name Cleanup -Value $cleanup
    return $jobHandle
}

# --- Switch input language hotkey (HKCU, no admin needed) ------------------
$script:HotkeyLabels = [ordered]@{
    '1' = 'Left Alt + Shift'
    '2' = 'Ctrl + Shift'
    '3' = 'Not Assigned'
    '4' = 'Grave Accent (`)'
}

function Get-InputHotkeyCode {
    try {
        return [string](Get-ItemProperty 'HKCU:\Keyboard Layout\Toggle' -Name 'Language Hotkey' -ErrorAction Stop).'Language Hotkey'
    } catch { return '3' }
}

function Set-InputHotkeyCode {
    param([string]$Code)
    if (-not (Test-Path 'HKCU:\Keyboard Layout\Toggle')) {
        New-Item -Path 'HKCU:\Keyboard Layout\Toggle' -Force | Out-Null
    }
    Set-ItemProperty 'HKCU:\Keyboard Layout\Toggle' -Name 'Language Hotkey' -Value $Code -Type String
    Set-ItemProperty 'HKCU:\Keyboard Layout\Toggle' -Name 'Layout Hotkey'   -Value $Code -Type String
}

# --- Time zone + NTP sync (admin) ------------------------------------------
# Get-TimeZone -ListAvailable is ~200 ms so we cache it the first time it's
# asked for. Cache lives for the lifetime of the script process.
$script:_TZCache = $null

function Get-AllTimeZones {
    if ($script:_TZCache) { return $script:_TZCache }
    try {
        $script:_TZCache = @(Get-TimeZone -ListAvailable -ErrorAction Stop |
            Sort-Object DisplayName |
            ForEach-Object { [pscustomobject]@{ Id = $_.Id; Display = $_.DisplayName } })
    } catch { $script:_TZCache = @() }
    return $script:_TZCache
}

function Get-CurrentTimeZoneId {
    try { return (Get-TimeZone -ErrorAction Stop).Id } catch { return '' }
}

function Set-CurrentTimeZoneId {
    param([string]$Id)
    Set-TimeZone -Id $Id -ErrorAction Stop
}

function Sync-NtpTime {
    # Make sure the Windows Time service is up so /resync has something to talk
    # to. Both calls return text; we just bubble exceptions up to the caller.
    & sc.exe config w32time start= auto 2>&1 | Out-Null
    Start-Service w32time -ErrorAction SilentlyContinue
    $out = & w32tm.exe /resync /force 2>&1
    return ($out | Out-String).Trim()
}

# --- Local Windows account password (admin) ---------------------------------
# Uses the built-in LocalAccounts module (Get-LocalUser/Set-LocalUser), same
# as every other Set-* here uses a native cmdlet over shelling out to net.exe.
# Operates on the local SAM database, so it works on a domain-joined machine
# too -- only a real Domain Controller would lack this module, and this tool
# only ever runs on end-user workstations.
function Get-LocalAccountsList {
    try {
        return @(Get-LocalUser -ErrorAction Stop | Sort-Object Name | ForEach-Object {
            [pscustomobject]@{ Name = $_.Name; Enabled = $_.Enabled }
        })
    } catch { return @() }
}

# WPF's PasswordBox has no plain-text display mode -- the item 7 "แสดง/ซ่อน"
# toggle swaps between a PasswordBox (masked) and a TextBox (visible),
# keeping only one of the pair Visible at a time (see Show-SystemSettingsDialog).
# This reads whichever one is currently showing. Defined at script scope (not
# nested inside Show-SystemSettingsDialog) so it's a plain, always-reachable
# command lookup for the factory-function continuations -- same reasoning as
# every other Set-*/Get-* helper here staying script-scoped rather than risking
# an untested closure-capture edge case for a nested function name.
function Get-PasswordFieldText {
    param($PasswordBox, $PlainTextBox)
    if ($PlainTextBox.Visibility -eq [System.Windows.Visibility]::Visible) { return $PlainTextBox.Text }
    return $PasswordBox.Password
}

function Set-LocalAccountPassword {
    param([string]$UserName, [securestring]$Password, [switch]$ForceChangeAtLogon)
    Set-LocalUser -Name $UserName -Password $Password -ErrorAction Stop
    if ($ForceChangeAtLogon) {
        # Set-LocalUser has no "must change at next logon" parameter -- the
        # ADSI PasswordExpired flag is the standard way to force it for a
        # local account without shelling out to net.exe.
        $adsiUser = [ADSI]("WinNT://$env:COMPUTERNAME/$UserName,user")
        $adsiUser.Put('PasswordExpired', 1)
        $adsiUser.SetInfo()
    }
}

# --- Update installed programs (winget) -------------------------------------
# Not gated on $elevated like items 1/2/3/6/7 above -- user-scope package
# upgrades work fine unelevated; winget itself just skips any system-scope
# package it can't touch without admin, same "best effort" shape as
# everything else in this dialog. Doesn't fit the checkbox+shared-Apply
# pattern the other 7 items use: this is a long-running action (can take
# several minutes) with streaming, per-package output, not a single
# instant value to set, so it gets its own buttons that run immediately.
function Test-WingetAvailable {
    return [bool](Get-Command winget -ErrorAction SilentlyContinue)
}

# Read one of winget's redirected streams to completion, line by line. Runs
# inside its own Runspace (see Start-WingetJob) -- never call this directly
# on a raw System.Threading.Thread. A bare PowerShell scriptblock invoked on
# a thread with no Runspace of its own crashes the *entire host process*
# (confirmed: even something as simple as Start-Sleep inside a raw
# [System.Threading.Thread]::new([System.Threading.ThreadStart]{...}) took
# down the whole .exe silently, with no error dialog, some moments after
# the call -- exactly the "clicked the button, nothing showed, then the
# whole program just closed" report this fixed). A Runspace is a fully
# separate, properly-initialized PowerShell engine instance, so cmdlets and
# language features work correctly on it.
$script:WingetStreamReaderScript = {
    param($StreamReader, $Queue, $Prefix)
    while (-not $StreamReader.EndOfStream) {
        $Queue.Enqueue($Prefix + $StreamReader.ReadLine())
    }
}

function Start-WingetJob {
    # Streams winget's output live via two background Runspaces (one per
    # stream) + a WinForms Timer draining a shared ConcurrentQueue.
    #
    # Two independent readers, not one thread reading both streams in turn
    # -- if winget fills the stderr pipe buffer while the reader is still
    # blocked reading stdout (or vice versa), the child stalls waiting for
    # someone to drain the full pipe, and never reaches the EOF the reader
    # is waiting on either. Two readers can't deadlock each other this way.
    #
    # Register-ObjectEvent (OutputDataReceived/ErrorDataReceived) was tried
    # first and does NOT crash, but empirically its queued actions only run
    # in one big burst right around when the process exits, not
    # incrementally while $form.ShowDialog() is blocking the message pump --
    # confirmed by tick-by-tick logging (dequeued=0, 0, 0 for several ticks,
    # then all lines at once). That defeats "live output for a long-running
    # command," so this uses actual background Runspaces instead, which are
    # not subject to that engine-idle-dispatch delay.
    #
    # OutputBox/StatusLabel/ButtonsToDisable are WPF controls now
    # (Show-SystemSettingsDialog is WPF) -- polling uses DispatcherTimer,
    # and ButtonsToDisable elements are toggled via .IsEnabled, not .Enabled.
    param(
        [string[]]$ArgumentList,
        [System.Windows.Controls.TextBox]$OutputBox,
        [System.Windows.Controls.TextBlock]$StatusLabel,
        [object[]]$ButtonsToDisable,
        # Optional -- invoked with the winget process's exit code once the
        # Tick handler's natural-completion branch runs. Lets a caller (the
        # item 8 "wait for this before restarting" checkbox in the shared
        # Apply handler) hook the real end of the job without duplicating
        # the Runspace/Timer plumbing above.
        [scriptblock]$OnComplete = $null
    )

    $OutputBox.Clear()
    $StatusLabel.Text = 'กำลังทำงาน... (อาจใช้เวลาหลายนาที)'
    foreach ($c in $ButtonsToDisable) { $c.IsEnabled = $false }

    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = 'winget'
    $psi.Arguments = ($ArgumentList -join ' ')
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true

    try {
        $proc = [System.Diagnostics.Process]::Start($psi)
    } catch {
        $OutputBox.Text = "เรียก winget ไม่สำเร็จ: $($_.Exception.Message)"
        $StatusLabel.Text = 'ล้มเหลว'
        foreach ($c in $ButtonsToDisable) { $c.IsEnabled = $true }
        return $null
    }

    $queue = [System.Collections.Concurrent.ConcurrentQueue[string]]::new()

    $rsOut = [runspacefactory]::CreateRunspace(); $rsOut.Open()
    $psOut = [powershell]::Create()
    $psOut.Runspace = $rsOut
    [void]$psOut.AddScript($script:WingetStreamReaderScript).AddArgument($proc.StandardOutput).AddArgument($queue).AddArgument('')
    $handleOut = $psOut.BeginInvoke()

    $rsErr = [runspacefactory]::CreateRunspace(); $rsErr.Open()
    $psErr = [powershell]::Create()
    $psErr.Runspace = $rsErr
    [void]$psErr.AddScript($script:WingetStreamReaderScript).AddArgument($proc.StandardError).AddArgument($queue).AddArgument('[stderr] ')
    $handleErr = $psErr.BeginInvoke()

    # Returned to the caller so it can force-clean this job if the dialog
    # closes before winget finishes -- see the Cleanup note below. IsDone
    # flips true once the Tick handler's own natural-completion branch runs.
    $jobHandle = [pscustomobject]@{ IsDone = $false }

    $timer = New-Object System.Windows.Threading.DispatcherTimer
    $timer.Interval = [TimeSpan]::FromMilliseconds(300)
    $tick = {
        $line = $null
        while ($queue.TryDequeue([ref]$line)) {
            $OutputBox.AppendText($line + "`r`n")
            $OutputBox.ScrollToEnd()
        }
        if ($proc.HasExited -and $handleOut.IsCompleted -and $handleErr.IsCompleted -and $queue.IsEmpty) {
            $timer.Stop()
            $StatusLabel.Text = if ($proc.ExitCode -eq 0) { 'เสร็จสิ้น' } else { "เสร็จสิ้น (exit code $($proc.ExitCode))" }
            foreach ($c in $ButtonsToDisable) { $c.IsEnabled = $true }
            try { $psOut.EndInvoke($handleOut) } catch {}
            try { $psErr.EndInvoke($handleErr) } catch {}
            $psOut.Dispose(); $rsOut.Close()
            $psErr.Dispose(); $rsErr.Close()
            $jobHandle.IsDone = $true
            if ($OnComplete) { & $OnComplete $proc.ExitCode }
        }
    }.GetNewClosure()
    $timer.Add_Tick($tick)
    $timer.Start()

    # Confirmed by testing: closing the dialog while winget is still running
    # (before this reaches the natural-completion branch above) left both
    # the winget.exe child process AND this function's two reader Runspaces
    # running orphaned in the background -- the Runspaces' worker threads
    # even kept the whole .exe process from exiting. Show-SystemSettingsDialog
    # calls this via its FormClosing handler whenever a job's IsDone is
    # still false when the dialog closes.
    $cleanup = {
        try { $timer.Stop() } catch {}
        try { if (-not $proc.HasExited) { $proc.Kill() } } catch {}
        try { $psOut.Stop() } catch {}
        try { $psErr.Stop() } catch {}
        try { $psOut.Dispose() } catch {}
        try { $psErr.Dispose() } catch {}
        try { $rsOut.Close() } catch {}
        try { $rsErr.Close() } catch {}
    }.GetNewClosure()
    Add-Member -InputObject $jobHandle -MemberType NoteProperty -Name Cleanup -Value $cleanup

    return $jobHandle
}

# --- Windows Update on/off (item 9) -----------------------------------------
# Four independent layers, all applied together, because any single one of
# these is unreliable -- or simply insufficient -- on its own on modern
# Windows 10/11:
#   1. The AU Group Policy registry keys (NoAutoUpdate/AUOptions) -- the
#      Windows Update client (wuauclt/UsoClient) honors these directly, on
#      every edition including Home, and they are NOT reset by the Windows
#      Update Medic Service the way a bare service-disable is. NOTE: this
#      only stops *automatic* background scan/download/install -- it does
#      NOT grey out the "Check for updates" button in Settings, confirmed
#      by testing (the button still ran a manual scan and found/offered an
#      update with only this key set). That's what layer 4 is for.
#   2. The wuauserv service itself (Stop + StartupType Disabled) -- gives an
#      immediate effect even before the policy is next read.
#   3. The \Microsoft\Windows\WindowsUpdate\ scheduled tasks that kick off
#      periodic scans -- disabling these means even a Medic-restored service
#      has nothing scheduling it to actually run.
#   4. `SetDisableUXWUAccess` under the parent WindowsUpdate policy key (not
#      the \AU subkey) -- the actual "Remove access to use all Windows
#      Update features" policy. This is what disables/greys out the manual
#      "Check for updates" button and the rest of the Settings > Windows
#      Update page, which layer 1 alone leaves fully clickable.
# None of these four requires a restart to take effect.
function Get-WindowsUpdateTasks {
    try { return @(Get-ScheduledTask -TaskPath '\Microsoft\Windows\WindowsUpdate\' -ErrorAction Stop) }
    catch { return @() }
}

function Get-WindowsUpdateStatus {
    # "ปิดใช้งาน" if ANY of the AU policy, the UX-access policy, or the
    # service says so -- a partially-applied state (e.g. policy set but
    # service still Automatic, left over from a build where Set-Service
    # silently no-op'd) should still read as disabled, not enabled, since
    # updates won't actually run.
    $policyOff = $false
    try {
        $v = Get-ItemProperty -Path 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU' -Name 'NoAutoUpdate' -ErrorAction Stop
        if ($v.NoAutoUpdate -eq 1) { $policyOff = $true }
    } catch {}
    $uxOff = $false
    try {
        $v = Get-ItemProperty -Path 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate' -Name 'SetDisableUXWUAccess' -ErrorAction Stop
        if ($v.SetDisableUXWUAccess -eq 1) { $uxOff = $true }
    } catch {}
    $svcOff = $false
    try {
        if ((Get-Service -Name wuauserv -ErrorAction Stop).StartType -eq 'Disabled') { $svcOff = $true }
    } catch {}
    if ($policyOff -or $uxOff -or $svcOff) { return 'ปิดใช้งาน' } else { return 'เปิดใช้งาน' }
}

function Set-WindowsUpdateEnabled {
    param([bool]$Enabled)
    $wuPath = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate'
    $auPath = "$wuPath\AU"
    if ($Enabled) {
        if (Test-Path $auPath) {
            Remove-ItemProperty -Path $auPath -Name 'NoAutoUpdate' -ErrorAction SilentlyContinue
            Remove-ItemProperty -Path $auPath -Name 'AUOptions' -ErrorAction SilentlyContinue
        }
        if (Test-Path $wuPath) {
            Remove-ItemProperty -Path $wuPath -Name 'SetDisableUXWUAccess' -ErrorAction SilentlyContinue
        }
        try { Set-Service -Name wuauserv -StartupType Manual -ErrorAction Stop } catch {}
        try { Start-Service -Name wuauserv -ErrorAction Stop } catch {}
        foreach ($t in Get-WindowsUpdateTasks) {
            try { Enable-ScheduledTask -InputObject $t -ErrorAction Stop | Out-Null } catch {}
        }
    } else {
        if (-not (Test-Path $auPath)) { New-Item -Path $auPath -Force | Out-Null }
        Set-ItemProperty -Path $auPath -Name 'NoAutoUpdate' -Value 1 -Type DWord
        Set-ItemProperty -Path $auPath -Name 'AUOptions' -Value 1 -Type DWord
        Set-ItemProperty -Path $wuPath -Name 'SetDisableUXWUAccess' -Value 1 -Type DWord
        try { Stop-Service -Name wuauserv -Force -ErrorAction Stop } catch {}
        try { Set-Service -Name wuauserv -StartupType Disabled -ErrorAction Stop } catch {}
        foreach ($t in Get-WindowsUpdateTasks) {
            try { Disable-ScheduledTask -InputObject $t -ErrorAction Stop | Out-Null } catch {}
        }
    }
    # Verify rather than trust each individual best-effort step above --
    # same "confirm, don't assume" principle as Add-LanguageAndDisplay.
    # Only the policy+service combo is checked (Get-WindowsUpdateStatus);
    # a stray scheduled task that failed to toggle doesn't fail the whole
    # operation on its own since the policy alone already stops real updates.
    $wanted = if ($Enabled) { 'เปิดใช้งาน' } else { 'ปิดใช้งาน' }
    if ((Get-WindowsUpdateStatus) -ne $wanted) {
        throw "ตั้งค่า Windows Update เป็น '$wanted' ไม่สำเร็จ — ตรวจสอบหลังตั้งค่าแล้วสถานะยังไม่ตรงกับที่ต้องการ"
    }
}

# --- Computer name validation (item 1) --------------------------------------
# Mirrors the real rules Windows itself enforces on a computer name
# (NetBIOS-compatible: 1-15 chars, letters/digits/hyphen only, not all-
# digit, no leading/trailing hyphen) -- matches what Settings > Rename
# this PC / Rename-Computer itself would accept, so a name this function
# passes won't turn around and get rejected by Windows a step later.
function Test-ValidComputerName {
    param([string]$Name)
    if ([string]::IsNullOrWhiteSpace($Name)) { return $false }
    if ($Name.Length -gt 15) { return $false }
    if ($Name -notmatch '^[A-Za-z0-9-]+$') { return $false }
    if ($Name.StartsWith('-') -or $Name.EndsWith('-')) { return $false }
    if ($Name -match '^[0-9]+$') { return $false }  # Windows disallows an all-numeric name
    return $true
}

# --- The dialog ------------------------------------------------------------
function Show-SystemSettingsDialog {
    # WPF rewrite -- see CLAUDE.md "UI redesign" -> Phase 3. Same 2-tab
    # design as the WinForms version (Tab1 = items needing Restart: 1/3/4,
    # Tab2 = items that don't: 2/5/6/7/8/9/10), same shared-Apply-per-tab
    # behavior, same async-job architecture (Start-DOModeJob/
    # Start-LanguagePackJob/Start-WingetJob, now polling via DispatcherTimer
    # -- see those functions), and the same factory-function pattern for
    # every Apply continuation/completion callback (New-Tab2Continuation,
    # New-DOCompleteHandler, New-Tab1Continuation, New-LangCompleteHandler)
    # -- .GetNewClosure() built directly inside a WPF Add_Click body still
    # captures nothing from the enclosing scope, exactly like the WinForms
    # bug documented in CLAUDE.md under "The .GetNewClosure()-inside-a-
    # delegate bug applies here too". Every control the continuations touch
    # rides along as an explicit property on $tab1Ctx/$tab2Ctx instead.
    #
    # Along the way this also fixes three pre-existing bugs found while
    # porting (none introduced by this rewrite, all present in the
    # WinForms version being replaced):
    #   - Item 2's Apply call site passed a nonexistent -TargetMode
    #     parameter to Start-DOModeJob (whose real parameter is -ModeName,
    #     an Internet/CdnOnly string) and never passed -ProgressBar/
    #     -StatusLabel at all -- ticking item 2 and clicking Apply would
    #     have thrown a parameter-binding error. Fixed to call it correctly.
    #   - Item 3's Apply handler called `Set-SystemLocale`, which is not a
    #     real cmdlet (only `Set-WinSystemLocale` exists, already wrapped
    #     by the existing `Set-SystemLocaleName` helper this dialog's own
    #     Get-side already uses) -- same class of typo'd-cmdlet bug as the
    #     Set-InputHotkey/Set-TimeZoneById/Add-UiLanguage ones already
    #     fixed elsewhere in this file. Fixed to call Set-SystemLocaleName.
    #   - Item 1's Apply handler validated the new computer name with its
    #     own inline regex instead of calling the already-defined
    #     Test-ValidComputerName -- missing that function's all-digit and
    #     leading/trailing-hyphen rejections, so a name it accepted could
    #     still be rejected by Windows itself a step later. Fixed to call
    #     Test-ValidComputerName.
    $elevated = Test-IsElevated

    # --- Gather current values up front (same as the WinForms version) ---
    $sysLoc     = Get-SystemLocaleName
    $dispLang   = Get-DisplayLanguageTag
    $listLangs  = Get-LanguageListTags
    $hasTh      = ($listLangs -contains 'th-TH')
    $curDO      = Get-DOMode
    $doLabel    = if ($script:DOModeLabels.Contains($curDO)) { $script:DOModeLabels[$curDO] } else { "Unknown ($curDO)" }
    $curHk      = Get-InputHotkeyCode
    $curHkLabel = if ($script:HotkeyLabels.Contains($curHk)) { $script:HotkeyLabels[$curHk] } else { "Unknown ($curHk)" }
    $curTzId    = Get-CurrentTimeZoneId
    $tzAll      = Get-AllTimeZones
    $curTzObj   = $tzAll | Where-Object { $_.Id -eq $curTzId } | Select-Object -First 1
    $curTzLabel = if ($curTzObj) { $curTzObj.Display } else { $curTzId }
    $localUsers7 = Get-LocalAccountsList
    $wingetOk   = Test-WingetAvailable
    $curWu      = Get-WindowsUpdateStatus

    $xaml = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Windows Config"
        Width="820" Height="860" MinWidth="760" MinHeight="560"
        WindowStartupLocation="CenterScreen"
        ResizeMode="CanResize"
        FontFamily="Segoe UI"
        Background="#F5F7FA">
  <Window.Resources>
    <!--DESIGN_SYSTEM-->
  </Window.Resources>
  <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="*"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>

    <TabControl Grid.Row="0" FontFamily="Segoe UI" FontSize="13" Background="{StaticResource Brush.Background}" BorderThickness="0">
      <TabItem Header="ต้องรีสตาร์ทเครื่อง">
        <Grid>
          <Grid.RowDefinitions>
            <RowDefinition Height="*"/>
            <RowDefinition Height="Auto"/>
          </Grid.RowDefinitions>
          <ScrollViewer Grid.Row="0" VerticalScrollBarVisibility="Auto" Padding="16">
            <StackPanel>

              <Border Style="{StaticResource Card}" Margin="0,0,0,16">
                <StackPanel>
                  <CheckBox x:Name="cb1" Style="{StaticResource Input.CheckBox}" FontWeight="SemiBold"/>
                  <Grid Margin="26,12,0,0">
                    <Grid.ColumnDefinitions><ColumnDefinition Width="70"/><ColumnDefinition Width="*"/></Grid.ColumnDefinitions>
                    <TextBlock Grid.Column="0" Text="ชื่อใหม่:" Style="{StaticResource FieldLabel}" VerticalAlignment="Top" Margin="0,8,0,0"/>
                    <StackPanel Grid.Column="1">
                      <TextBox x:Name="tbNewName" Style="{StaticResource Input.TextBox}" Width="280" HorizontalAlignment="Left"/>
                      <TextBlock Text="A-Z 0-9 - ไม่เกิน 15 ตัว, ต้องรีสตาร์ท" Style="{StaticResource Text.Caption}" Margin="0,6,0,0"/>
                    </StackPanel>
                  </Grid>
                </StackPanel>
              </Border>

              <Border Style="{StaticResource Card}" Margin="0,0,0,16">
                <StackPanel>
                  <CheckBox x:Name="cb3" Style="{StaticResource Input.CheckBox}" FontWeight="SemiBold"/>
                  <StackPanel Margin="26,12,0,0">
                    <StackPanel Orientation="Horizontal">
                      <RadioButton x:Name="rbLocTH" GroupName="grpLocale" Style="{StaticResource Input.RadioButton}" Content="Thai (th-TH)" Margin="0,0,24,0"/>
                      <RadioButton x:Name="rbLocEN" GroupName="grpLocale" Style="{StaticResource Input.RadioButton}" Content="English (en-US)"/>
                    </StackPanel>
                    <TextBlock Text="ต้องรีสตาร์ท" Style="{StaticResource Text.Caption}" Margin="0,8,0,0"/>
                  </StackPanel>
                </StackPanel>
              </Border>

              <Border Style="{StaticResource Card}">
                <StackPanel>
                  <CheckBox x:Name="cb4" Style="{StaticResource Input.CheckBox}" FontWeight="SemiBold"/>
                  <StackPanel Margin="26,12,0,0">
                    <RadioButton x:Name="rbDispAdd" GroupName="grpDispLang" Style="{StaticResource Input.RadioButton}" Content="เพิ่ม Thai เข้ารายการ + ติดตั้ง language pack (ต้อง Admin)" Margin="0,0,0,8"/>
                    <RadioButton x:Name="rbDispSetTh" GroupName="grpDispLang" Style="{StaticResource Input.RadioButton}" Content="ตั้ง Thai เป็น Windows Display Language" Margin="0,0,0,8"/>
                    <RadioButton x:Name="rbDispSetEn" GroupName="grpDispLang" Style="{StaticResource Input.RadioButton}" Content="ตั้ง English เป็น Windows Display Language"/>
                  </StackPanel>
                </StackPanel>
              </Border>

            </StackPanel>
          </ScrollViewer>
          <Border Grid.Row="1" Background="#F5F6F8" BorderBrush="{StaticResource Brush.Border}" BorderThickness="0,1,0,0" Padding="16,10,16,12">
            <StackPanel>
              <TextBlock x:Name="t1Status" Style="{StaticResource Text.Status}" FontWeight="SemiBold" Foreground="{StaticResource Brush.Primary}" Margin="0,0,0,8"/>
              <ProgressBar x:Name="t1Progress" Height="8" Minimum="0" Maximum="100" Margin="0,0,0,10"/>
              <Grid>
                <Grid.ColumnDefinitions><ColumnDefinition Width="Auto"/><ColumnDefinition Width="*"/></Grid.ColumnDefinitions>
                <Button x:Name="t1BtnElev" Grid.Column="0" Content="เปิดใหม่แบบ Administrator" Style="{StaticResource Btn.Secondary}" Width="210"/>
                <StackPanel Grid.Column="1" Orientation="Horizontal" HorizontalAlignment="Right">
                  <Button x:Name="t1BtnCancel" Content="ยกเลิก" Style="{StaticResource Btn.Secondary}" Width="90" Margin="0,0,10,0"/>
                  <Button x:Name="t1BtnApply" Content="Apply &amp; Restart" Style="{StaticResource Btn.Primary}" Width="160"/>
                </StackPanel>
              </Grid>
            </StackPanel>
          </Border>
        </Grid>
      </TabItem>

      <TabItem Header="ไม่ต้องรีสตาร์ทเครื่อง">
        <Grid>
          <Grid.RowDefinitions>
            <RowDefinition Height="*"/>
            <RowDefinition Height="Auto"/>
          </Grid.RowDefinitions>
          <ScrollViewer Grid.Row="0" VerticalScrollBarVisibility="Auto" Padding="16">
            <StackPanel>

              <Border Style="{StaticResource Card}" Margin="0,0,0,16">
                <StackPanel>
                  <CheckBox x:Name="cb2" Style="{StaticResource Input.CheckBox}" FontWeight="SemiBold"/>
                  <StackPanel Margin="26,12,0,0" Orientation="Horizontal">
                    <RadioButton x:Name="rbDOOff" GroupName="grpDO" Style="{StaticResource Input.RadioButton}" Content="ปิด" Margin="0,0,24,0"/>
                    <RadioButton x:Name="rbDOOn" GroupName="grpDO" Style="{StaticResource Input.RadioButton}" Content="เปิด"/>
                  </StackPanel>
                </StackPanel>
              </Border>

              <Border Style="{StaticResource Card}" Margin="0,0,0,16">
                <StackPanel>
                  <CheckBox x:Name="cb5" Style="{StaticResource Input.CheckBox}" FontWeight="SemiBold"/>
                  <WrapPanel Margin="26,12,0,0">
                    <RadioButton x:Name="rbHk1" GroupName="grpHotkey" Style="{StaticResource Input.RadioButton}" Content="Left Alt + Shift" Margin="0,0,24,8"/>
                    <RadioButton x:Name="rbHk2" GroupName="grpHotkey" Style="{StaticResource Input.RadioButton}" Content="Ctrl + Shift" Margin="0,0,24,8"/>
                    <RadioButton x:Name="rbHk3" GroupName="grpHotkey" Style="{StaticResource Input.RadioButton}" Content="Not Assigned" Margin="0,0,24,8"/>
                    <RadioButton x:Name="rbHk4" GroupName="grpHotkey" Style="{StaticResource Input.RadioButton}" Content="Grave Accent ( ` )" Margin="0,0,24,8"/>
                  </WrapPanel>
                </StackPanel>
              </Border>

              <Border Style="{StaticResource Card}" Margin="0,0,0,16">
                <StackPanel>
                  <CheckBox x:Name="cb6" Style="{StaticResource Input.CheckBox}" FontWeight="SemiBold"/>
                  <StackPanel Margin="26,12,0,0">
                    <ComboBox x:Name="cbTZ" Style="{StaticResource Input.ComboBox}" HorizontalAlignment="Stretch"/>
                    <CheckBox x:Name="cbSyncNtp" Style="{StaticResource Input.CheckBox}" Content="ซิงค์วันที่/เวลาจากอินเทอร์เน็ตหลัง Apply (w32tm /resync)" Margin="0,10,0,0"/>
                  </StackPanel>
                </StackPanel>
              </Border>

              <Border Style="{StaticResource Card}" Margin="0,0,0,16">
                <StackPanel>
                  <CheckBox x:Name="cb7" Content="ตั้งรหัสผ่านบัญชี Windows" Style="{StaticResource Input.CheckBox}" FontWeight="SemiBold"/>
                  <StackPanel Margin="26,12,0,0">
                    <Grid Margin="0,0,0,4">
                      <Grid.ColumnDefinitions><ColumnDefinition Width="70"/><ColumnDefinition Width="*"/></Grid.ColumnDefinitions>
                      <TextBlock Grid.Column="0" Text="บัญชี:" Style="{StaticResource FieldLabel}"/>
                      <ComboBox x:Name="cbUser7" Grid.Column="1" Style="{StaticResource Input.ComboBox}" HorizontalAlignment="Left" Width="280"/>
                    </Grid>
                    <TextBlock x:Name="lblNoUsers7" Text="(หาบัญชี local user ไม่พบ)" Style="{StaticResource Text.Caption}" Foreground="{StaticResource Brush.Danger}" Visibility="Collapsed" Margin="70,0,0,0"/>
                    <Grid Margin="0,14,0,10">
                      <Grid.ColumnDefinitions>
                        <ColumnDefinition Width="95"/>
                        <ColumnDefinition Width="130"/>
                        <ColumnDefinition Width="65"/>
                        <ColumnDefinition Width="16"/>
                        <ColumnDefinition Width="115"/>
                        <ColumnDefinition Width="130"/>
                        <ColumnDefinition Width="65"/>
                      </Grid.ColumnDefinitions>
                      <TextBlock Grid.Column="0" Text="รหัสผ่านใหม่:" Style="{StaticResource FieldLabel}" VerticalAlignment="Center"/>
                      <Grid Grid.Column="1">
                        <PasswordBox x:Name="pwBox1" Style="{StaticResource Input.PasswordBox}"/>
                        <TextBox x:Name="tbPw1Visible" Style="{StaticResource Input.TextBox}" Visibility="Collapsed"/>
                      </Grid>
                      <Button x:Name="btnShowPw1" Grid.Column="2" Content="แสดง" Style="{StaticResource Btn.Secondary}" Height="36" Margin="6,0,0,0"/>
                      <TextBlock Grid.Column="4" Text="ยืนยันรหัสผ่าน:" Style="{StaticResource FieldLabel}" VerticalAlignment="Center"/>
                      <Grid Grid.Column="5">
                        <PasswordBox x:Name="pwBox2" Style="{StaticResource Input.PasswordBox}"/>
                        <TextBox x:Name="tbPw2Visible" Style="{StaticResource Input.TextBox}" Visibility="Collapsed"/>
                      </Grid>
                      <Button x:Name="btnShowPw2" Grid.Column="6" Content="แสดง" Style="{StaticResource Btn.Secondary}" Height="36" Margin="6,0,0,0"/>
                    </Grid>
                    <CheckBox x:Name="cbForceChange7" Content="บังคับให้เปลี่ยนรหัสผ่านตอน login ครั้งถัดไป" Style="{StaticResource Input.CheckBox}"/>
                  </StackPanel>
                </StackPanel>
              </Border>

              <Border Style="{StaticResource Card}" Margin="0,0,0,16">
                <StackPanel>
                  <TextBlock Text="อัปเดตโปรแกรม (winget)" Style="{StaticResource Text.Label}" FontWeight="SemiBold"/>
                  <CheckBox x:Name="cb8" Content="อัปเดตโปรแกรมทั้งหมด (winget) — รอจนเสร็จก่อนค่อย Apply ต่อ" Style="{StaticResource Input.CheckBox}" Margin="0,10,0,0"/>
                  <TextBlock x:Name="lblStatus8" Text="สถานะ: ยังไม่เริ่ม" Style="{StaticResource Text.Caption}" Margin="0,10,0,6"/>
                  <TextBox x:Name="tbOutput8" FontFamily="Consolas" FontSize="11" Height="160" IsReadOnly="True" TextWrapping="NoWrap"
                           AcceptsReturn="True" VerticalScrollBarVisibility="Auto" HorizontalScrollBarVisibility="Auto"
                           Background="#F8F9FA" BorderBrush="{StaticResource Brush.Border}" BorderThickness="1" Padding="8"/>
                </StackPanel>
              </Border>

              <Border Style="{StaticResource Card}" Margin="0,0,0,16">
                <StackPanel>
                  <CheckBox x:Name="cb9" Style="{StaticResource Input.CheckBox}" FontWeight="SemiBold"/>
                  <StackPanel Margin="26,12,0,0">
                    <StackPanel Orientation="Horizontal">
                      <RadioButton x:Name="rbWuOn" GroupName="grpWU" Style="{StaticResource Input.RadioButton}" Content="เปิดใช้งาน Windows Update" Margin="0,0,24,0"/>
                      <RadioButton x:Name="rbWuOff" GroupName="grpWU" Style="{StaticResource Input.RadioButton}" Content="ปิดใช้งาน Windows Update"/>
                    </StackPanel>
                    <TextBlock Text="(ปิด = เครื่องจะไม่ตรวจ/ติดตั้งอัปเดตเองอีก จนกว่าจะเปิดกลับ)" Style="{StaticResource Text.Caption}" Margin="0,8,0,0"/>
                  </StackPanel>
                </StackPanel>
              </Border>

              <Border Style="{StaticResource Card}">
                <StackPanel>
                  <TextBlock x:Name="lbl10" Text="SmartCleanAI — ล้าง/ปรับแต่ง Windows ด้วยเครื่องมือภายนอก (Win11Debloat)" Style="{StaticResource Text.Label}" FontWeight="SemiBold"/>
                  <TextBlock Text="ดาวน์โหลด+รันสคริปต์จากอินเทอร์เน็ต (raphi.re) — ต้องต่ออินเทอร์เน็ต ทำงานทันทีเมื่อกด ไม่ต้องกด Apply" Style="{StaticResource Text.Caption}" Margin="0,6,0,10"/>
                  <Button x:Name="btnSmartClean" Content="เปิด SmartCleanAI" Style="{StaticResource Btn.Secondary}" Width="200" HorizontalAlignment="Left"/>
                </StackPanel>
              </Border>

            </StackPanel>
          </ScrollViewer>
          <Border Grid.Row="1" Background="#F5F6F8" BorderBrush="{StaticResource Brush.Border}" BorderThickness="0,1,0,0" Padding="16,10,16,12">
            <StackPanel>
              <TextBlock x:Name="t2Status" Style="{StaticResource Text.Status}" FontWeight="SemiBold" Foreground="{StaticResource Brush.Primary}" Margin="0,0,0,8"/>
              <ProgressBar x:Name="t2Progress" Height="8" Minimum="0" Maximum="100" Margin="0,0,0,10"/>
              <Grid>
                <Grid.ColumnDefinitions><ColumnDefinition Width="Auto"/><ColumnDefinition Width="*"/></Grid.ColumnDefinitions>
                <Button x:Name="t2BtnElev" Grid.Column="0" Content="เปิดใหม่แบบ Administrator" Style="{StaticResource Btn.Secondary}" Width="210"/>
                <StackPanel Grid.Column="1" Orientation="Horizontal" HorizontalAlignment="Right">
                  <Button x:Name="t2BtnCancel" Content="ยกเลิก" Style="{StaticResource Btn.Secondary}" Width="90" Margin="0,0,10,0"/>
                  <Button x:Name="t2BtnApply" Content="Apply" Style="{StaticResource Btn.Primary}" Width="160"/>
                </StackPanel>
              </Grid>
            </StackPanel>
          </Border>
        </Grid>
      </TabItem>
    </TabControl>

    <Border Grid.Row="1" Background="{StaticResource Brush.Background}" Padding="16,6">
      <Grid>
        <Grid.ColumnDefinitions><ColumnDefinition Width="Auto"/><ColumnDefinition Width="*"/></Grid.ColumnDefinitions>
        <TextBlock x:Name="lblVersion" Grid.Column="0" Style="{StaticResource Text.Caption}"/>
        <TextBlock x:Name="lblAdmin" Grid.Column="1" Style="{StaticResource Text.Caption}" HorizontalAlignment="Right" FontWeight="SemiBold"/>
      </Grid>
    </Border>
  </Grid>
</Window>
'@

    $window = New-DesignedWindow -WindowXaml $xaml
    $window.Title = "Windows Config — v$($script:APP_VERSION)"

    # Clamp initial size to the work area on small screens, same as Show-MainWindow.
    $workArea = [System.Windows.SystemParameters]::WorkArea
    $window.Width  = [Math]::Min(820, $workArea.Width  - 40)
    $window.Height = [Math]::Min(860, $workArea.Height - 40)

    $t1Status    = $window.FindName('t1Status')
    $t1Progress  = $window.FindName('t1Progress')
    $t1BtnElev   = $window.FindName('t1BtnElev')
    $t1BtnApply  = $window.FindName('t1BtnApply')
    $t1BtnCancel = $window.FindName('t1BtnCancel')
    $t2Status    = $window.FindName('t2Status')
    $t2Progress  = $window.FindName('t2Progress')
    $t2BtnElev   = $window.FindName('t2BtnElev')
    $t2BtnApply  = $window.FindName('t2BtnApply')
    $t2BtnCancel = $window.FindName('t2BtnCancel')
    $lblVersion  = $window.FindName('lblVersion')
    $lblAdmin    = $window.FindName('lblAdmin')

    $cb1        = $window.FindName('cb1')
    $tbNewName  = $window.FindName('tbNewName')
    $cb3        = $window.FindName('cb3')
    $rbLocTH    = $window.FindName('rbLocTH')
    $rbLocEN    = $window.FindName('rbLocEN')
    $cb4        = $window.FindName('cb4')
    $rbDispAdd   = $window.FindName('rbDispAdd')
    $rbDispSetTh = $window.FindName('rbDispSetTh')
    $rbDispSetEn = $window.FindName('rbDispSetEn')

    $cb2     = $window.FindName('cb2')
    $rbDOOff = $window.FindName('rbDOOff')
    $rbDOOn  = $window.FindName('rbDOOn')
    $cb5     = $window.FindName('cb5')
    $rbHk1 = $window.FindName('rbHk1'); $rbHk2 = $window.FindName('rbHk2')
    $rbHk3 = $window.FindName('rbHk3'); $rbHk4 = $window.FindName('rbHk4')
    $cb6       = $window.FindName('cb6')
    $cbTZ      = $window.FindName('cbTZ')
    $cbSyncNtp = $window.FindName('cbSyncNtp')
    $cb7            = $window.FindName('cb7')
    $cbUser7        = $window.FindName('cbUser7')
    $lblNoUsers7    = $window.FindName('lblNoUsers7')
    $pwBox1         = $window.FindName('pwBox1')
    $tbPw1Visible   = $window.FindName('tbPw1Visible')
    $btnShowPw1     = $window.FindName('btnShowPw1')
    $pwBox2         = $window.FindName('pwBox2')
    $tbPw2Visible   = $window.FindName('tbPw2Visible')
    $btnShowPw2     = $window.FindName('btnShowPw2')
    $cbForceChange7 = $window.FindName('cbForceChange7')
    $cb8        = $window.FindName('cb8')
    $lblStatus8 = $window.FindName('lblStatus8')
    $tbOutput8  = $window.FindName('tbOutput8')
    $cb9     = $window.FindName('cb9')
    $rbWuOn  = $window.FindName('rbWuOn')
    $rbWuOff = $window.FindName('rbWuOff')
    $lbl10         = $window.FindName('lbl10')
    $btnSmartClean = $window.FindName('btnSmartClean')

    # --- Overall status footer ---
    $lblVersion.Text = "เวอร์ชัน $($script:APP_VERSION)"
    if ($elevated) {
        $lblAdmin.Text = 'Administrator'
        $lblAdmin.Foreground = [System.Windows.Media.SolidColorBrush]::new([System.Windows.Media.Color]::FromRgb(0, 120, 0))
    } else {
        $lblAdmin.Text = 'ไม่ใช่ Administrator — บางข้อถูกล็อก'
        $lblAdmin.Foreground = [System.Windows.Media.SolidColorBrush]::new([System.Windows.Media.Color]::FromRgb(180, 0, 0))
    }
    $t1BtnElev.IsEnabled = (-not $elevated)
    $t2BtnElev.IsEnabled = (-not $elevated)
    $t1BtnElev.Add_Click({ Restart-Elevated })
    $t2BtnElev.Add_Click({ Restart-Elevated })

    # --- Item 1: Rename Computer ---
    $cb1.Content = "Rename Computer — ปัจจุบัน: $env:COMPUTERNAME"
    if (-not $elevated) { $cb1.IsEnabled = $false; $cb1.Content = "$($cb1.Content)  [ต้อง Admin]" }
    $cb1.Add_Checked({ $tbNewName.IsEnabled = $true })
    $cb1.Add_Unchecked({ $tbNewName.IsEnabled = $false })

    # --- Item 3: System Locale ---
    $cb3.Content = "System Locale (non-Unicode) — ปัจจุบัน: $sysLoc"
    if (-not $elevated) { $cb3.IsEnabled = $false; $cb3.Content = "$($cb3.Content)  [ต้อง Admin]" }
    if ($sysLoc -like 'th*') { $rbLocTH.IsChecked = $true } else { $rbLocEN.IsChecked = $true }
    $cb3.Add_Checked({ $rbLocTH.IsEnabled = $true; $rbLocEN.IsEnabled = $true })
    $cb3.Add_Unchecked({ $rbLocTH.IsEnabled = $false; $rbLocEN.IsEnabled = $false })

    # --- Item 4: Display Language ---
    $cb4.Content = "Display Language — ปัจจุบัน: $dispLang   |   ในรายการ: $($listLangs -join ', ')"
    if (-not $hasTh) { $rbDispAdd.IsChecked = $true } else { $rbDispSetTh.IsChecked = $true }
    $cb4.Add_Checked({
        $rbDispAdd.IsEnabled   = $elevated
        $rbDispSetTh.IsEnabled = $true
        $rbDispSetEn.IsEnabled = $true
    })
    $cb4.Add_Unchecked({
        $rbDispAdd.IsEnabled   = $false
        $rbDispSetTh.IsEnabled = $false
        $rbDispSetEn.IsEnabled = $false
    })

    # --- Item 2: Delivery Optimization ---
    $cb2.Content = "Delivery Optimization — สถานะปัจจุบัน: $doLabel"
    if (-not $elevated) { $cb2.IsEnabled = $false; $cb2.Content = "$($cb2.Content)  [ต้อง Admin]" }
    if ($curDO -eq 0) { $rbDOOff.IsChecked = $true } else { $rbDOOn.IsChecked = $true }
    $cb2.Add_Checked({ $rbDOOff.IsEnabled = $true; $rbDOOn.IsEnabled = $true })
    $cb2.Add_Unchecked({ $rbDOOff.IsEnabled = $false; $rbDOOn.IsEnabled = $false })

    # --- Item 5: Input Hotkey ---
    $cb5.Content = "Switch Input Language Hotkey — ปัจจุบัน: $curHkLabel"
    switch ($curHk) {
        '1' { $rbHk1.IsChecked = $true }
        '2' { $rbHk2.IsChecked = $true }
        '3' { $rbHk3.IsChecked = $true }
        '4' { $rbHk4.IsChecked = $true }
        default { $rbHk3.IsChecked = $true }
    }
    $cb5.Add_Checked({ $rbHk1.IsEnabled=$true; $rbHk2.IsEnabled=$true; $rbHk3.IsEnabled=$true; $rbHk4.IsEnabled=$true })
    $cb5.Add_Unchecked({ $rbHk1.IsEnabled=$false; $rbHk2.IsEnabled=$false; $rbHk3.IsEnabled=$false; $rbHk4.IsEnabled=$false })

    # --- Item 6: Time Zone ---
    $cb6.Content = "Time Zone — ปัจจุบัน: $curTzLabel"
    if (-not $elevated) { $cb6.IsEnabled = $false; $cb6.Content = "$($cb6.Content)  [ต้อง Admin]" }
    $script:_TZDisplayToId = @{}
    foreach ($tz in $tzAll) { [void]$cbTZ.Items.Add([string]$tz.Display); $script:_TZDisplayToId[$tz.Display] = $tz.Id }
    if ($curTzObj) { $cbTZ.SelectedItem = $curTzObj.Display } elseif ($cbTZ.Items.Count -gt 0) { $cbTZ.SelectedIndex = 0 }
    $cbSyncNtp.IsChecked = $true
    $cb6.Add_Checked({ $cbTZ.IsEnabled = $true; $cbSyncNtp.IsEnabled = $true })
    $cb6.Add_Unchecked({ $cbTZ.IsEnabled = $false; $cbSyncNtp.IsEnabled = $false })

    # --- Item 7: Local Account Password ---
    if (-not $elevated) { $cb7.IsEnabled = $false; $cb7.Content = "$($cb7.Content)  [ต้อง Admin]" }
    $isWin11 = [System.Environment]::OSVersion.Version.Build -ge 22000
    $curUserIdx7 = -1
    for ($i = 0; $i -lt $localUsers7.Count; $i++) {
        [void]$cbUser7.Items.Add($(if ($localUsers7[$i].Enabled) { $localUsers7[$i].Name } else { "$($localUsers7[$i].Name) (ปิดใช้งาน)" }))
        if ($localUsers7[$i].Name -eq $env:USERNAME) { $curUserIdx7 = $i }
    }
    if ($curUserIdx7 -ge 0) { $cbUser7.SelectedIndex = $curUserIdx7 } elseif ($cbUser7.Items.Count -gt 0) { $cbUser7.SelectedIndex = 0 }
    $cbUser7.IsEnabled = $false   # ล็อกไว้เฉพาะ user ปัจจุบันเท่านั้น
    if ($localUsers7.Count -eq 0) { $lblNoUsers7.Visibility = 'Visible' }
    if (-not $isWin11) { $cbForceChange7.IsEnabled = $false; $cbForceChange7.Content = "$($cbForceChange7.Content)  [Windows 11 เท่านั้น]" }
    $cb7.Add_Checked({
        if ($isWin11) { $cbForceChange7.IsEnabled=$true }
        $pwBox1.IsEnabled=$true; $tbPw1Visible.IsEnabled=$true; $btnShowPw1.IsEnabled=$true
        $pwBox2.IsEnabled=$true; $tbPw2Visible.IsEnabled=$true; $btnShowPw2.IsEnabled=$true
    })
    $cb7.Add_Unchecked({
        $cbUser7.IsEnabled=$false; $cbForceChange7.IsEnabled=$false
        $pwBox1.IsEnabled=$false; $tbPw1Visible.IsEnabled=$false; $btnShowPw1.IsEnabled=$false
        $pwBox2.IsEnabled=$false; $tbPw2Visible.IsEnabled=$false; $btnShowPw2.IsEnabled=$false
    })
    # Show/hide toggles: keep whichever control becomes hidden in sync with
    # whichever becomes visible, so the "current" password text is always
    # readable from whichever one is on screen (see Get-PasswordFieldText).
    $btnShowPw1.Add_Click({
        if ($pwBox1.Visibility -eq [System.Windows.Visibility]::Visible) {
            $tbPw1Visible.Text = $pwBox1.Password
            $pwBox1.Visibility = 'Collapsed'; $tbPw1Visible.Visibility = 'Visible'
            $btnShowPw1.Content = 'ซ่อน'
        } else {
            $pwBox1.Password = $tbPw1Visible.Text
            $tbPw1Visible.Visibility = 'Collapsed'; $pwBox1.Visibility = 'Visible'
            $btnShowPw1.Content = 'แสดง'
        }
    })
    $btnShowPw2.Add_Click({
        if ($pwBox2.Visibility -eq [System.Windows.Visibility]::Visible) {
            $tbPw2Visible.Text = $pwBox2.Password
            $pwBox2.Visibility = 'Collapsed'; $tbPw2Visible.Visibility = 'Visible'
            $btnShowPw2.Content = 'ซ่อน'
        } else {
            $pwBox2.Password = $tbPw2Visible.Text
            $tbPw2Visible.Visibility = 'Collapsed'; $pwBox2.Visibility = 'Visible'
            $btnShowPw2.Content = 'แสดง'
        }
    })

    # --- Item 8: winget ---
    if (-not $wingetOk) { $cb8.IsEnabled = $false; $tbOutput8.Text = 'ไม่พบ winget บนเครื่องนี้ — ต้องติดตั้ง "App Installer" จาก Microsoft Store ก่อน' }

    # --- Item 9: Windows Update ---
    $cb9.Content = "Windows Update — ปัจจุบัน: $curWu"
    if (-not $elevated) { $cb9.IsEnabled = $false; $cb9.Content = "$($cb9.Content)  [ต้อง Admin]" }
    if ($curWu -eq 'ปิดใช้งาน') { $rbWuOff.IsChecked = $true } else { $rbWuOn.IsChecked = $true }
    $cb9.Add_Checked({ $rbWuOn.IsEnabled=$true; $rbWuOff.IsEnabled=$true })
    $cb9.Add_Unchecked({ $rbWuOn.IsEnabled=$false; $rbWuOff.IsEnabled=$false })

    # --- Item 10: SmartCleanAI ---
    if (-not $elevated) { $lbl10.Text = "$($lbl10.Text)  [ต้อง Admin]" }
    $btnSmartClean.IsEnabled = $elevated
    $btnSmartClean.Add_Click({
        $confirm = [System.Windows.Forms.MessageBox]::Show(
            "เครื่องมือนี้จะดาวน์โหลดและรันสคริปต์จาก raphi.re (Win11Debloat) ด้วยสิทธิ์ Administrator`nการเปลี่ยนแปลงส่วนใหญ่ย้อนกลับได้ยาก`n`nต้องการดำเนินการต่อหรือไม่?",
            'ยืนยัน SmartCleanAI', 'YesNo', 'Warning')
        if ($confirm -ne [System.Windows.Forms.DialogResult]::Yes) { return }
        try {
            Start-Process powershell -ArgumentList @('-NoExit', '-Command', '& ([scriptblock]::Create((irm "https://debloat.raphi.re/")))')
        } catch {
            [System.Windows.Forms.MessageBox]::Show("เปิด SmartCleanAI ไม่สำเร็จ: $($_.Exception.Message)", 'ผิดพลาด', 'OK', 'Error') | Out-Null
        }
    })

    # Shared Apply state -- same pattern as the WinForms version.
    $batchState = [pscustomobject]@{ Running = $false; WingetJob = $null; LangJob = $null; DOJob = $null }

    # Lock list used during Apply to disable all interactive controls.
    $dialogLock = @(
        $t1BtnApply, $t1BtnCancel,
        $t2BtnApply, $t2BtnCancel,
        $cb1, $cb3, $cb4,
        $cb2, $cb5, $cb6, $cb7, $cb8, $cb9, $btnSmartClean
    )

    $t1 = [pscustomobject]@{ StatusLbl = $t1Status; ProgressBar = $t1Progress; BtnApply = $t1BtnApply; BtnCancel = $t1BtnCancel }
    $t2 = [pscustomobject]@{ StatusLbl = $t2Status; ProgressBar = $t2Progress; BtnApply = $t2BtnApply; BtnCancel = $t2BtnCancel }

    # Forces a WPF render pass so status-label text updates are visible
    # before a slow synchronous step runs -- the WPF equivalent of the
    # WinForms version's [System.Windows.Forms.Application]::DoEvents()
    # calls, matching the idiom Show-MainWindow's btnRefresh handler
    # already uses. A scriptblock VARIABLE, not a nested `function` --
    # .GetNewClosure() only captures variables from the enclosing scope, it
    # does not carry along sibling function definitions. A bare
    # `Update-DialogUi` call from inside New-Tab2Continuation's returned
    # closure (built via .GetNewClosure()) throws "The term 'Update-DialogUi'
    # is not recognized" the moment that closure actually runs -- hit in the
    # field ticking item 7 and clicking Apply. Threaded through $tab1Ctx/
    # $tab2Ctx below (same "explicit context property, not an ambient
    # reference" pattern as every other control the continuations touch) so
    # it resolves inside the closure the same way $Ctx.Cb7 etc. do.
    $updateDialogUi = {
        $window.Dispatcher.Invoke([action]{}, [System.Windows.Threading.DispatcherPriority]::Render)
    }

    # Context objects for the Apply-continuation factory functions below --
    # see CLAUDE.md "The .GetNewClosure()-inside-a-delegate bug applies here
    # too". Every control the continuation logic touches rides along
    # explicitly via one of these context objects instead of being read as
    # an ambient closure variable, which does not survive a
    # .GetNewClosure() built directly inside a WPF Add_Click body either.
    $tab2Ctx = [pscustomobject]@{
        T2 = $t2; UpdateUi = $updateDialogUi
        Cb5 = $cb5; RbHk1 = $rbHk1; RbHk2 = $rbHk2; RbHk3 = $rbHk3
        Cb6 = $cb6; CbTZ = $cbTZ; TZMap = $script:_TZDisplayToId; CbSyncNtp = $cbSyncNtp
        Cb7 = $cb7; PwBox1 = $pwBox1; TxtBox1 = $tbPw1Visible; PwBox2 = $pwBox2; TxtBox2 = $tbPw2Visible
        CbUser7 = $cbUser7; LocalUsers7 = $localUsers7; CbForceChange7 = $cbForceChange7
        Cb9 = $cb9; RbWuOn = $rbWuOn
        Cb8 = $cb8; WingetOk = $wingetOk; TbOutput8 = $tbOutput8; LblStatus8 = $lblStatus8
    }
    $tab1Ctx = [pscustomobject]@{ T1 = $t1; UpdateUi = $updateDialogUi }

    # Factory functions: each builds and returns its continuation/completion
    # scriptblock via .GetNewClosure() from inside a NORMAL function call
    # (not a WPF event delegate) -- this is the only construction confirmed
    # (in the WinForms version of this dialog) to capture correctly.
    function New-Tab2Continuation {
        param($Ctx)
        return {
            param($appliedArg, $errorsArg, $formRef, $lockRef, $batchRef)

            # 5. Hotkey
            if ($Ctx.Cb5.IsChecked) {
                $Ctx.T2.StatusLbl.Text = 'ตั้งค่า Hotkey...'; & $Ctx.UpdateUi
                $wantedHk = if ($Ctx.RbHk1.IsChecked) { '1' } elseif ($Ctx.RbHk2.IsChecked) { '2' } elseif ($Ctx.RbHk3.IsChecked) { '3' } else { '4' }
                try { Set-InputHotkeyCode -Code $wantedHk; $appliedArg.Add("Hotkey แล้ว") } catch { $errorsArg.Add("Hotkey: $($_.Exception.Message)") }
            }

            # 6. Time Zone
            if ($Ctx.Cb6.IsChecked) {
                $Ctx.T2.StatusLbl.Text = 'ตั้งค่า Time Zone...'; & $Ctx.UpdateUi
                $selDisp = [string]$Ctx.CbTZ.SelectedItem
                $tzId    = if ($Ctx.TZMap.ContainsKey($selDisp)) { $Ctx.TZMap[$selDisp] } else { $selDisp }
                try {
                    Set-CurrentTimeZoneId -Id $tzId
                    $appliedArg.Add("Time Zone: $selDisp")
                    if ($Ctx.CbSyncNtp.IsChecked) { try { w32tm /resync /force 2>$null | Out-Null } catch {} }
                } catch { $errorsArg.Add("Time Zone: $($_.Exception.Message)") }
            }

            # 7. Password
            if ($Ctx.Cb7.IsChecked) {
                $Ctx.T2.StatusLbl.Text = 'ตั้งรหัสผ่าน...'; & $Ctx.UpdateUi
                $pw1 = Get-PasswordFieldText -PasswordBox $Ctx.PwBox1 -PlainTextBox $Ctx.TxtBox1
                $pw2 = Get-PasswordFieldText -PasswordBox $Ctx.PwBox2 -PlainTextBox $Ctx.TxtBox2
                if ($pw1 -ne $pw2) { $errorsArg.Add('รหัสผ่านไม่ตรงกัน') }
                elseif ([string]::IsNullOrEmpty($pw1)) { $errorsArg.Add('รหัสผ่านว่าง') }
                else {
                    $si = $Ctx.CbUser7.SelectedIndex
                    if ($si -ge 0 -and $si -lt $Ctx.LocalUsers7.Count) {
                        try {
                            $securePw = ConvertTo-SecureString -String $pw1 -AsPlainText -Force
                            Set-LocalAccountPassword -UserName $Ctx.LocalUsers7[$si].Name -Password $securePw -ForceChangeAtLogon:$Ctx.CbForceChange7.IsChecked
                            $appliedArg.Add("รหัสผ่าน $($Ctx.LocalUsers7[$si].Name)")
                        } catch { $errorsArg.Add("รหัสผ่าน: $($_.Exception.Message)") }
                    }
                }
            }

            # 9. Windows Update
            if ($Ctx.Cb9.IsChecked) {
                $Ctx.T2.StatusLbl.Text = 'ตั้งค่า Windows Update...'; & $Ctx.UpdateUi
                try { Set-WindowsUpdateEnabled -Enabled ($Ctx.RbWuOn.IsChecked); $appliedArg.Add("Windows Update: $(if($Ctx.RbWuOn.IsChecked){'เปิด'}else{'ปิด'})") } catch { $errorsArg.Add("Windows Update: $($_.Exception.Message)") }
            }

            # 8. Winget (async, last)
            if ($Ctx.Cb8.IsChecked -and $Ctx.WingetOk) {
                $Ctx.T2.StatusLbl.Text = 'อัปเดต winget...'; $Ctx.T2.ProgressBar.IsIndeterminate = $true; & $Ctx.UpdateUi
                $onWingetDone = {
                    param($exitCode)
                    try {
                        $Ctx.T2.ProgressBar.IsIndeterminate = $false; $Ctx.T2.ProgressBar.Value = 100
                        if ([int]$exitCode -eq 0 -or [int]$exitCode -eq -1978335212) { $appliedArg.Add('winget upgrade --all สำเร็จ') }
                        else { $errorsArg.Add("winget exit $exitCode") }
                    } catch {}
                    $batchRef.Running = $false; $Ctx.T2.StatusLbl.Text = ''
                    foreach ($c in $lockRef) { $c.IsEnabled = $true }
                    $formRef.Tag = @{ Applied = @($appliedArg); Errors = @($errorsArg); NeedsRestart = $false; NeedsLogout = $false }
                    $formRef.Close()
                }.GetNewClosure()
                $batchRef.WingetJob = Start-WingetJob -ArgumentList @('upgrade','--all','--include-unknown','--silent','--accept-package-agreements','--accept-source-agreements') -OutputBox $Ctx.TbOutput8 -StatusLabel $Ctx.LblStatus8 -ButtonsToDisable $lockRef -OnComplete $onWingetDone
                return
            }

            # Done, no async job
            $batchRef.Running = $false; $Ctx.T2.StatusLbl.Text = ''
            foreach ($c in $lockRef) { $c.IsEnabled = $true }
            $formRef.Tag = @{ Applied = @($appliedArg); Errors = @($errorsArg); NeedsRestart = $false; NeedsLogout = $false }
            $formRef.Close()
        }.GetNewClosure()
    }

    function New-DOCompleteHandler {
        param($Ctx, $Applied, $Errors, $ModeLabel2, $ContinueAfterDO, $FormRef, $LockRef, $BatchRef)
        return {
            param($res)
            try {
                if ($res.Success) { $Applied.Add("Delivery Optimization: $ModeLabel2") }
                else { $Errors.Add("Delivery Optimization: $($res.Error)") }
                & $ContinueAfterDO $Applied $Errors $FormRef $LockRef $BatchRef
            } catch {
                $BatchRef.Running = $false
                foreach ($c in $LockRef) { $c.IsEnabled = $true }
                $Ctx.T2.StatusLbl.Text = ''
            }
        }.GetNewClosure()
    }

    function New-Tab1Continuation {
        param($Ctx)
        return {
            param($appliedArg, $errorsArg, $needsRestartArg, $needsLogoutArg, $formRef, $lockRef, $batchRef)
            $batchRef.Running = $false; $Ctx.T1.StatusLbl.Text = ''
            $Ctx.T1.ProgressBar.IsIndeterminate = $false; $Ctx.T1.ProgressBar.Value = 0
            foreach ($c in $lockRef) { $c.IsEnabled = $true }
            try { $formRef.Tag = @{ Applied = @($appliedArg); Errors = @($errorsArg); NeedsRestart = $needsRestartArg; NeedsLogout = $needsLogoutArg }; $formRef.Close() } catch {}
        }.GetNewClosure()
    }

    function New-LangCompleteHandler {
        param($Ctx, $Applied, $Errors, $NeedsRestartRef, $NeedsLogoutRef, $ContinueAfterItem4, $FormRef, $LockRef, $BatchRef)
        return {
            param($res)
            try {
                $Ctx.T1.StatusLbl.Text = ''; $Ctx.T1.ProgressBar.IsIndeterminate = $false
                if ($res.Success) {
                    try { Set-WinUILanguageOverride -Language 'th-TH'; $Applied.Add('ตั้ง Thai Display + Language pack (มีผลหลัง Logout)'); $NeedsLogoutRef.Value = $true }
                    catch { $Applied.Add('ติดตั้ง Language pack สำเร็จ') }
                } else { $Errors.Add("Language pack: $($res.Error)") }
                & $ContinueAfterItem4 $Applied $Errors $NeedsRestartRef.Value $NeedsLogoutRef.Value $FormRef $LockRef $BatchRef
            } catch {
                $BatchRef.Running = $false
                foreach ($c in $LockRef) { $c.IsEnabled = $true }
                $Ctx.T1.StatusLbl.Text = ''
            }
        }.GetNewClosure()
    }

    # Window Closing: block close during any running Apply -- WPF's
    # Closing event mirrors WinForms' FormClosing (a CancelEventArgs on
    # $_ / $PSItem, cancel via $_.Cancel = $true).
    $window.Add_Closing({
        if ($batchState.Running) {
            $_.Cancel = $true
            [System.Windows.Forms.MessageBox]::Show(
                'กำลังทำงานอยู่ — กรุณารอให้เสร็จก่อนปิด', 'กรุณารอ', 'OK', 'Warning') | Out-Null
        }
    })

    # Cancel buttons
    $t1BtnCancel.Add_Click({ if (-not $batchState.Running) { $window.Close() } })
    $t2BtnCancel.Add_Click({ if (-not $batchState.Running) { $window.Close() } })

    # ─────────────────────────────────────────────────────────────────────
    # TAB 2 APPLY (items 2, 5, 6, 7, 8, 9 — no restart)
    # ─────────────────────────────────────────────────────────────────────
    $t2BtnApply.Add_Click({
        $anyTicked = $cb2.IsChecked -or $cb5.IsChecked -or $cb6.IsChecked -or $cb7.IsChecked -or $cb8.IsChecked -or $cb9.IsChecked
        if (-not $anyTicked) {
            [System.Windows.Forms.MessageBox]::Show('ยังไม่ได้เลือกข้อใดเลย', 'Nothing to do', 'OK', 'Information') | Out-Null
            return
        }
        $applied = [System.Collections.Generic.List[string]]::new()
        $errors  = [System.Collections.Generic.List[string]]::new()
        $batchState.Running = $true
        foreach ($c in $dialogLock) { $c.IsEnabled = $false }
        $t2Status.Text = 'กำลัง Apply...'; & $updateDialogUi

        # Safety net: any exception here must never escape unhandled -- see
        # CLAUDE.md "Apply flow hardening". An uncaught exception from a
        # Click handler leaves $batchState.Running stuck $true, and the
        # Closing handler refuses to close the dialog unconditionally
        # while that's true.
        try {
            $continueAfterDO = New-Tab2Continuation -Ctx $tab2Ctx

            # 2. Delivery Optimization (async)
            if ($cb2.IsChecked) {
                $targetDOName = if ($rbDOOff.IsChecked) { 'CdnOnly' } else { 'Internet' }
                $modeLabel2   = if ($rbDOOff.IsChecked) { 'ปิด' } else { 'เปิด' }
                $t2Status.Text = 'Delivery Optimization...'; & $updateDialogUi
                $onDODone = New-DOCompleteHandler -Ctx $tab2Ctx -Applied $applied -Errors $errors -ModeLabel2 $modeLabel2 `
                    -ContinueAfterDO $continueAfterDO -FormRef $window -LockRef $dialogLock -BatchRef $batchState
                $batchState.DOJob = Start-DOModeJob -ModeName $targetDOName -ProgressBar $t2Progress -StatusLabel $t2Status -OnComplete $onDODone
                return
            }

            & $continueAfterDO $applied $errors $window $dialogLock $batchState
        } catch {
            $batchState.Running = $false
            foreach ($c in $dialogLock) { $c.IsEnabled = $true }
            $t2Status.Text = ''
            [System.Windows.Forms.MessageBox]::Show("เกิดข้อผิดพลาดที่ไม่คาดคิด: $($_.Exception.Message)", 'ผิดพลาด', 'OK', 'Error') | Out-Null
        }
    })

    # ─────────────────────────────────────────────────────────────────────
    # TAB 1 APPLY (items 1, 3, 4 — restart required)
    # ─────────────────────────────────────────────────────────────────────
    $t1BtnApply.Add_Click({
        $anyTicked = $cb1.IsChecked -or $cb3.IsChecked -or $cb4.IsChecked
        if (-not $anyTicked) {
            [System.Windows.Forms.MessageBox]::Show('ยังไม่ได้เลือกข้อใดเลย', 'Nothing to do', 'OK', 'Information') | Out-Null
            return
        }
        $applied      = [System.Collections.Generic.List[string]]::new()
        $errors       = [System.Collections.Generic.List[string]]::new()
        $needsRestart = $false
        $needsLogout  = $false
        $batchState.Running = $true
        foreach ($c in $dialogLock) { $c.IsEnabled = $false }
        $t1Status.Text = 'กำลัง Apply...'; & $updateDialogUi

        try {
            # 1. Rename
            if ($cb1.IsChecked) {
                $t1Status.Text = 'กำลัง Rename...'; & $updateDialogUi
                $nn = $tbNewName.Text.Trim()
                if (-not (Test-ValidComputerName -Name $nn)) {
                    $errors.Add('ชื่อเครื่องไม่ถูกต้อง (A-Z 0-9 - ไม่เกิน 15 ตัว ห้ามขึ้นต้น/ลงท้ายด้วย - และห้ามเป็นตัวเลขล้วน)')
                } else {
                    try { Rename-Computer -NewName $nn -Force -ErrorAction Stop; $applied.Add("เปลี่ยนชื่อเครื่อง: $nn (มีผลหลัง Restart)"); $needsRestart = $true }
                    catch { $errors.Add("Rename: $($_.Exception.Message)") }
                }
            }

            # 3. System Locale
            if ($cb3.IsChecked) {
                $t1Status.Text = 'กำลังตั้ง System Locale...'; & $updateDialogUi
                $targetLoc = if ($rbLocTH.IsChecked) { 'th-TH' } else { 'en-US' }
                try { Set-SystemLocaleName -Tag $targetLoc; $applied.Add("System Locale: $targetLoc (มีผลหลัง Restart)"); $needsRestart = $true }
                catch { $errors.Add("System Locale: $($_.Exception.Message)") }
            }

            # continueAfterItem4: close window after item 4 completes (sync or async)
            $continueAfterItem4 = New-Tab1Continuation -Ctx $tab1Ctx

            # 4. Display Language
            if ($cb4.IsChecked) {
                if ($rbDispSetEn.IsChecked) {
                    try { Set-WinUILanguageOverride -Language 'en-US'; $applied.Add('ตั้ง English Display (มีผลหลัง Logout)'); $needsLogout = $true }
                    catch { $errors.Add("Display Language: $($_.Exception.Message)") }
                    & $continueAfterItem4 $applied $errors $needsRestart $needsLogout $window $dialogLock $batchState
                    return
                }
                try {
                    $t1Status.Text = 'ตั้งค่า Display Language...'; & $updateDialogUi
                    if ((Get-LanguageListTags) -notcontains 'th-TH') {
                        if (-not $elevated) { throw 'ต้อง Admin เพื่อเพิ่ม Thai' }
                        $langList = Get-WinUserLanguageList
                        $langList.Add('th-TH')
                        Set-WinUserLanguageList -LanguageList $langList -Force -ErrorAction Stop
                    }
                } catch {
                    $errors.Add("Display Language: $($_.Exception.Message)")
                    & $continueAfterItem4 $applied $errors $needsRestart $needsLogout $window $dialogLock $batchState
                    return
                }
                $onLangDone = New-LangCompleteHandler -Ctx $tab1Ctx -Applied $applied -Errors $errors `
                    -NeedsRestartRef ([ref]$needsRestart) -NeedsLogoutRef ([ref]$needsLogout) `
                    -ContinueAfterItem4 $continueAfterItem4 -FormRef $window -LockRef $dialogLock -BatchRef $batchState
                $batchState.LangJob = Start-LanguagePackJob -Tag 'th-TH' -ProgressBar $t1Progress -StatusLabel $t1Status -OnComplete $onLangDone
                return
            }

            & $continueAfterItem4 $applied $errors $needsRestart $needsLogout $window $dialogLock $batchState
        } catch {
            $batchState.Running = $false
            foreach ($c in $dialogLock) { $c.IsEnabled = $true }
            $t1Status.Text = ''
            [System.Windows.Forms.MessageBox]::Show("เกิดข้อผิดพลาดที่ไม่คาดคิด: $($_.Exception.Message)", 'ผิดพลาด', 'OK', 'Error') | Out-Null
        }
    })

    [void]$window.ShowDialog()

    if ($window.Tag) {
        $r = $window.Tag
        $summary = ''
        if ($r.Applied -and $r.Applied.Count -gt 0) { $summary += "ทำสำเร็จ:`n" + ($r.Applied -join "`n") + "`n`n" }
        if ($r.Errors  -and $r.Errors.Count  -gt 0) { $summary += "ผิดพลาด:`n" + ($r.Errors  -join "`n") }
        $icon  = if ($r.Errors.Count -and -not $r.Applied.Count) { 'Error' } else { 'Information' }
        $title = if ($r.Errors.Count -and -not $r.Applied.Count) { 'ล้มเหลว' } else { 'ผลการทำงาน' }
        [System.Windows.Forms.MessageBox]::Show($summary, $title, 'OK', $icon) | Out-Null
        if ($r.NeedsRestart) { Show-RestartPrompt }
        elseif ($r.NeedsLogout) { Show-LogoutPrompt }
    }
}

# Shared shape behind Show-RestartPrompt/Show-LogoutPrompt below -- WPF
# rewrite, see CLAUDE.md "UI redesign". The two were already documented as
# deliberately mirroring each other's shape; this factors that shape into
# one place instead of two near-identical control trees. $OnConfirm is a
# plain scriptblock PARAMETER of this function (not built via
# .GetNewClosure() inside a delegate), so the Yes button's Click handler
# can safely read it directly -- same safe pattern as every other
# non-GetNewClosure Add_Click in this file.
function Show-CountdownConfirmDialog {
    param(
        [string]$Title,
        [string]$Message,
        [string]$ConfirmButtonText,
        [string]$CancelConsequenceText,
        [scriptblock]$OnConfirm,
        [int]$CountdownSeconds = 10
    )
    $xaml = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Confirm"
        Width="440" SizeToContent="Height"
        WindowStartupLocation="CenterScreen"
        ResizeMode="NoResize"
        Topmost="True"
        FontFamily="Segoe UI"
        Background="#F5F7FA">
  <Window.Resources>
    <!--DESIGN_SYSTEM-->
  </Window.Resources>
  <Border Style="{StaticResource Card}" Margin="20">
    <StackPanel>
      <TextBlock x:Name="lblMsg" Style="{StaticResource Text.Body}"/>
      <TextBlock x:Name="lblCountdown" Style="{StaticResource Text.Caption}" Margin="0,14,0,0"/>
      <StackPanel Orientation="Horizontal" HorizontalAlignment="Right" Margin="0,20,0,0">
        <Button x:Name="btnNo" Content="ยกเลิก" Style="{StaticResource Btn.Secondary}" Width="110" Margin="0,0,10,0"/>
        <Button x:Name="btnYes" Style="{StaticResource Btn.Danger}" Width="220"/>
      </StackPanel>
    </StackPanel>
  </Border>
</Window>
'@
    $window       = New-DesignedWindow -WindowXaml $xaml
    $lblMsg       = $window.FindName('lblMsg')
    $lblCountdown = $window.FindName('lblCountdown')
    $btnYes       = $window.FindName('btnYes')
    $btnNo        = $window.FindName('btnNo')

    $window.Title     = $Title
    $lblMsg.Text      = $Message
    $btnYes.Content   = $ConfirmButtonText

    $script:_countdownRemaining = $CountdownSeconds
    $lblCountdown.Text = "ถ้าไม่ตัดสินใจภายใน $($script:_countdownRemaining) วินาที หน้าต่างนี้จะปิดเอง ($CancelConsequenceText)"

    $timer = New-Object System.Windows.Threading.DispatcherTimer
    $timer.Interval = [TimeSpan]::FromSeconds(1)
    $timer.Add_Tick({
        $script:_countdownRemaining--
        $lblCountdown.Text = "ถ้าไม่ตัดสินใจภายใน $($script:_countdownRemaining) วินาที หน้าต่างนี้จะปิดเอง ($CancelConsequenceText)"
        if ($script:_countdownRemaining -le 0) { $timer.Stop(); $window.Close() }
    })
    $timer.Start()

    $btnYes.Add_Click({
        $timer.Stop()
        try {
            & $OnConfirm
        } catch {
            [System.Windows.Forms.MessageBox]::Show("ผิดพลาด: $($_.Exception.Message)", 'Error', 'OK', 'Error') | Out-Null
        }
        $window.Close()
    })
    $btnNo.Add_Click({ $timer.Stop(); $window.Close() })

    [void]$window.ShowDialog()
    $timer.Stop()
}

function Show-RestartPrompt {
    # Auto-closing 10-second prompt. OK -> shutdown.exe /r /t 10 (Windows adds
    # its own 10s grace and toast). Cancel or 10s timeout -> close, no restart.
    Show-CountdownConfirmDialog -Title 'Restart Required' `
        -Message ('การตั้งค่าบางอย่างต้องรีสตาร์ทจึงจะมีผล' + "`r`n" + 'ต้องการรีสตาร์ทตอนนี้ไหม?') `
        -ConfirmButtonText 'ตกลง (รีสตาร์ทใน 10 วิ)' `
        -CancelConsequenceText 'ไม่รีสตาร์ท' `
        -OnConfirm { & shutdown.exe /r /t 10 /c 'IT Asset Sync: รีสตาร์ทตามคำขอ' | Out-Null }
}

function Show-LogoutPrompt {
    # Fires only when item 7 just changed the password of the account this
    # tool is currently running as (see the $env:USERNAME check where
    # $needsLogout is set) -- a local account password change is already
    # live the instant Set-LocalUser returns, Windows never requires a
    # restart OR a forced logout for it to take effect. This prompt exists
    # purely so the tech can verify the new password actually works (by
    # signing back in with it) before leaving the site, not because Windows
    # demands it. Unlike Show-RestartPrompt, `shutdown /l` has no /t
    # grace-period switch -- only this popup's own 10-second decision
    # window is delayed; clicking "ตกลง" logs off immediately with no
    # further countdown or chance to save work, so make sure the tech
    # understands that before clicking it.
    Show-CountdownConfirmDialog -Title 'Logout Required' `
        -Message ('ตั้งรหัสผ่านใหม่ให้บัญชีที่ใช้งานอยู่ขณะนี้แล้ว' + "`r`n" + 'ต้องการออกจากระบบตอนนี้เพื่อทดสอบรหัสผ่านใหม่ไหม?') `
        -ConfirmButtonText 'ตกลง (ออกจากระบบทันที)' `
        -CancelConsequenceText 'ไม่ออกจากระบบ' `
        -OnConfirm { & shutdown.exe /l | Out-Null }
}

# === Entry point ============================================================
# Diagnostic mode: set ITASSET_DIAG_MODE=1 before launching (works on the
# compiled .exe too, unlike ITASSET_LIBRARY_MODE which only helps for a raw
# .ps1) to see exactly what Get-ExeDirectory/Get-SessionPath resolve to on
# THIS machine, without going through the normal login flow. The exe is
# built with -NoConsole so Write-Host never shows -- a MessageBox is the
# only way to surface this from the compiled binary. Never prints the
# actual token value.
if ($env:ITASSET_DIAG_MODE -eq '1') {
    $exeDir = Get-ExeDirectory
    $sessionPath = Get-SessionPath
    $onUsb = $sessionPath.StartsWith($exeDir, [StringComparison]::OrdinalIgnoreCase)
    $lines = @(
        "PSCommandPath        : $PSCommandPath"
        "MainModule.FileName  : $([System.Diagnostics.Process]::GetCurrentProcess().MainModule.FileName)"
        "Get-ExeDirectory ->  : $exeDir"
        "Get-SessionPath  ->  : $sessionPath"
        "Path is next to exe (not %LOCALAPPDATA% fallback) : $onUsb"
        ""
    )
    if (Test-Path $sessionPath) {
        try {
            $raw = Get-Content $sessionPath -Raw | ConvertFrom-Json
            $lines += "session.json exists. has token: $([bool]$raw.token), expires_at: $($raw.expires_at), user: $($raw.user.username)"
        } catch {
            $lines += "session.json exists but failed to parse: $($_.Exception.Message)"
        }
    } else {
        $lines += "session.json does NOT exist at that path."
    }
    $readResult = Read-Session
    $lines += "Read-Session -> $(if ($readResult) { 'valid session (would skip login)' } else { 'null (would force login prompt)' })"
    [System.Windows.Forms.MessageBox]::Show(($lines -join "`r`n"), 'Session cache diagnostic', 'OK', 'Information') | Out-Null
    exit 0
}

# When $env:ITASSET_LIBRARY_MODE is set, skip the GUI launch so other scripts
# can dot-source this file and call functions like Get-SystemInfo headlessly.
if (-not $env:ITASSET_LIBRARY_MODE) {
    try {
        # Single-instance guard. A `Global\` named Mutex is machine-wide (not
        # per-session), so two copies launched under different Windows logins
        # (e.g. one local, one over RDP) still block each other -- two copies
        # racing the same session.json cache file, or two winget jobs firing
        # at once, produced confusing errors, not corruption, but there's no
        # reason to allow it. Creating a Global mutex can fail on a locked-down
        # machine (permissions); fail OPEN (let the app launch normally) in
        # that case rather than block every launch over an unrelated quirk --
        # missing this check occasionally is far cheaper than the app
        # refusing to start at all.
        try {
            $createdNew = $false
            $script:AppMutex = New-Object System.Threading.Mutex($true, 'Global\ITAssetSync_SingleInstance', [ref]$createdNew)
            if (-not $createdNew) {
                [System.Windows.Forms.MessageBox]::Show(
                    'โปรแกรม IT Asset Sync กำลังทำงานอยู่แล้ว กรุณาใช้หน้าต่างที่เปิดอยู่',
                    'กำลังทำงานอยู่แล้ว', 'OK', 'Information') | Out-Null
                exit 0
            }
        } catch {}

        $script:Config = Read-Config
        $script:Session = $null
        # Step 1: ensure we have a server URL. First-run installations have no
        # baked URL (or one the user wants to override -- e.g. dev build later
        # repointed at DuckDNS), so the Server Setup dialog runs before login.
        # Subsequent launches read the saved override from %LOCALAPPDATA% and
        # skip straight to step 2.
        if (-not (Test-ConfigUrlValid $script:Config)) {
            $ok = Show-ServerSetupDialog
            if (-not $ok) { exit 0 }
            $script:Config = Read-Config
        } else {
            $reach = Test-ServerAuthentic -Url $script:Config.webAppUrl
            if (-not $reach.ok) {
                $ok = Show-ServerSetupDialog -InitialError "เชื่อมต่อไม่ได้: $($reach.reason)`r`nกรุณาตรวจสอบ URL หรือติดต่อผู้ดูแลระบบ"
                if (-not $ok) { exit 0 }
                $script:Config = Read-Config
            }
        }
        # Step 2: Bearer login. Reuses any cached session next to the exe
        # (see Get-SessionPath) so it follows the USB stick across machines.
        # Login is mandatory -- if the user cancels or closes the dialog
        # (Cancel button, "เปลี่ยน URL" abandoned partway, or the window's own
        # X), Ensure-LoggedIn returns $false and the app exits instead of
        # falling through to the main window. Previously the return value
        # was discarded (`Ensure-LoggedIn | Out-Null`), so canceling login
        # silently still opened the fully-working main window -- confirmed
        # in production as "no login required, app still works."
        if (-not (Ensure-LoggedIn)) { exit 0 }
        $script:LogoutRequested = $false
        while ($true) {
            # Step 3: main application window
            Show-MainWindow (Get-SystemInfo)
            if (-not $script:LogoutRequested) { break }
            $script:LogoutRequested = $false
            if (-not (Ensure-LoggedIn)) { break }
        }
    } catch {
        [System.Windows.Forms.MessageBox]::Show("Fatal error: $($_.Exception.Message)", 'Error', 'OK', 'Error') | Out-Null
        exit 1
    }
}
