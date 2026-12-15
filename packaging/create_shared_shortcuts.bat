@echo off
rem Keep this file UTF-8 without BOM and CRLF line endings: the PowerShell
rem block below is executed by reading this very file. Saving as ANSI or with
rem a BOM breaks the first line with no usable error message.
rem IMPORTANT: the cmd section above "# POWERSHELL-BEGIN" must stay ASCII-only.
rem cmd reads it with the OEM code page (CP950 here), and UTF-8 Chinese bytes
rem can decode into "&" or "|", which cmd then treats as a command separator.
rem Two modes: no argument = create the two shortcuts (admin, once);
rem "full" / "entry" = what the shortcuts run: copy the exe to this PC when
rem the share copy changed, then start the local copy with --db-dir.
setlocal
if /i "%~1"=="full" goto :LAUNCH
if /i "%~1"=="entry" goto :LAUNCH

set "PSD_SOURCE_DIR=%~dp0"
set "PSD_BAT_FILE=%~f0"

powershell.exe -NoLogo -NoProfile -Command "$content = [IO.File]::ReadAllText($env:PSD_BAT_FILE, [Text.Encoding]::UTF8); $marker = '# POWERSHELL-BEGIN'; $start = $content.LastIndexOf($marker); if ($start -lt 0) { throw 'PowerShell section not found.' }; Invoke-Expression $content.Substring($start + $marker.Length)"

set "PSD_EXIT=%ERRORLEVEL%"
echo.
pause
exit /b %PSD_EXIT%

:LAUNCH
rem Built-in cmd commands only, no messages: this runs minimized on every click.
rem Never rely on the current directory: started from UNC, cmd switches to C:\Windows.
rem SRC must not end with "\": the exe would read \" as an escaped quote.
set "SRC=%~dp0"
set "SRC=%SRC:~0,-1%"
set "EXE=Police-Entry-Manager.exe"
if /i "%~1"=="full" set "EXE=Police-Document-Manager.exe"
if not defined ProgramData goto :RUN_SHARE
rem One copy per PC: under LOCALAPPDATA every Windows account kept its own copy.
set "DST=%ProgramData%\PoliceDocSys"
if not exist "%SRC%\%EXE%" goto :RUN_FALLBACK
rem ProgramData lets other accounts only read what one account created, so the
rem creator opens the folder to every signed-in account (Authenticated Users,
rem which includes domain accounts); otherwise nobody else could update the copy.
if not exist "%DST%\" mkdir "%DST%" 2>nul && icacls "%DST%" /grant "*S-1-5-11:(OI)(CI)M" /q >nul 2>nul
if not exist "%DST%\" goto :RUN_SHARE

rem robocopy /L only compares size and time: 0 = same, 1-7 = differs, 8+ = error.
robocopy "%SRC%" "%DST%" "%EXE%" /L /R:0 /W:0 /NJH /NJS /NFL /NDL /NP >nul 2>nul
set "RC=%ERRORLEVEL%"
if %RC% GEQ 8 goto :RUN_FALLBACK
call :CHECK_EXE
if "%RC%"=="0" if defined ISEXE goto :RUN_LOCAL

rem Claim a private number with mkdir (only one process can create a folder):
rem %RANDOM% is identical for every cmd started in the same second.
set /a N=0
:CLAIM
set /a N+=1
if %N% GTR 20 goto :RUN_FALLBACK
set "T=%RANDOM%%N%"
if exist "%DST%\%EXE%.%T%.new" goto :CLAIM
if exist "%DST%\%EXE%.%T%.old" goto :CLAIM
mkdir "%DST%\%EXE%.%T%.claim" 2>nul || goto :CLAIM

rem A running exe cannot be overwritten but can be renamed: copy to .new,
rem rename the current one to .old, then rename .new into place.
copy /y "%SRC%\%EXE%" "%DST%\%EXE%.%T%.new" >nul 2>nul || goto :SWAP_FAILED
if not exist "%DST%\%EXE%.%T%.new" goto :SWAP_FAILED
call :CHECK_EXE
if not defined ISEXE goto :SWAP_IN
ren "%DST%\%EXE%" "%EXE%.%T%.old" 2>nul
if not exist "%DST%\%EXE%.%T%.old" goto :SWAP_FAILED
:SWAP_IN
ren "%DST%\%EXE%.%T%.new" "%EXE%" 2>nul
if not exist "%DST%\%EXE%.%T%.new" goto :SWAP_DONE
rem Swap-in failed. If another launcher already put a file in place keep it,
rem otherwise put our .old back.
call :CHECK_EXE
if not defined ISEXE if exist "%DST%\%EXE%.%T%.old" ren "%DST%\%EXE%.%T%.old" "%EXE%" 2>nul
:SWAP_FAILED
del /f /q "%DST%\%EXE%.%T%.new" 2>nul
rmdir "%DST%\%EXE%.%T%.claim" 2>nul
goto :RUN_FALLBACK
:SWAP_DONE
rmdir "%DST%\%EXE%.%T%.claim" 2>nul
goto :RUN_LOCAL

:RUN_FALLBACK
call :CHECK_EXE
if not defined ISEXE goto :RUN_SHARE
:RUN_LOCAL
call :CHECK_EXE
if not defined ISEXE goto :RUN_SHARE
rem Old copies still running cannot be deleted; they go on a later click.
del /q "%DST%\*.old" 2>nul
set "RUN=%DST%\%EXE%"
goto :START
:RUN_SHARE
set "RUN=%SRC%\%EXE%"
:START
rem Test switch: record what would be started instead of starting it.
rem No start /D: it fails outright when that folder does not exist.
if not defined PSD_LAUNCH_DRYRUN_LOG goto :START_REAL
>>"%PSD_LAUNCH_DRYRUN_LOG%" echo "%RUN%" --db-dir "%SRC%"
exit /b 0
:START_REAL
start "" "%RUN%" --db-dir "%SRC%"
exit /b 0

:CHECK_EXE
rem ISEXE=1 only when the local exe exists as a file. Read the attributes:
rem if exist "P\" is also true for files under some folders (seen under
rem LOCALAPPDATA on Windows 11).
set "ISEXE="
set "ATTR="
for %%F in ("%DST%\%EXE%") do set "ATTR=%%~aF"
if defined ATTR if /i not "%ATTR:~0,1%"=="d" set "ISEXE=1"
exit /b 0

# POWERSHELL-BEGIN
$ErrorActionPreference = 'Stop'
$notNetworkMessage = '目前資料夾不是 SMB/UNC 網路路徑，也不在本機任何分享底下；請從網路分享、映射網路磁碟，或伺服器上已分享的資料夾內執行。'
$retryMessage = '請修復網路連線後重新執行 BAT。'

function Resolve-LocalShare([string] $localPath) {
    # 管理者直接在伺服器本機執行時，路徑是 C:\... 而非 UNC。
    # 取「Path 能對上且最長」的分享，組回 \\本機名稱\分享名\剩餘路徑。
    # ⚠️ 只認一般磁碟分享（Type 0）並排除 C$／D$／ADMIN$ 這類管理共用：
    # 管理共用一定存在且涵蓋整顆磁碟，若不排除，任何本機路徑都會被解成
    # \\本機\D$\...，做出一般使用者根本打不開的捷徑。
    try {
        $shares = @(Get-CimInstance -ClassName Win32_Share -ErrorAction Stop |
            Where-Object {
                $_.Path -and $_.Path -match '^[A-Za-z]:' -and
                $_.Type -eq 0 -and -not ([string] $_.Name).EndsWith('$')
            })
    } catch {
        return $null
    }
    $best = $null
    $bestLength = -1
    foreach ($share in $shares) {
        $sharePath = ([string] $share.Path).TrimEnd([char] 92)
        $isSame = $localPath.Equals($sharePath, [StringComparison]::OrdinalIgnoreCase)
        $isChild = $localPath.StartsWith($sharePath + [char] 92,
            [StringComparison]::OrdinalIgnoreCase)
        if (($isSame -or $isChild) -and $sharePath.Length -gt $bestLength) {
            $best = $share
            $bestLength = $sharePath.Length
        }
    }
    if ($null -eq $best) { return $null }
    $rest = $localPath.Substring($bestLength).TrimStart([char] 92)
    $unc = [string] ([char] 92) + [char] 92 + $env:COMPUTERNAME + [char] 92 + $best.Name
    if ($rest) { $unc = $unc + [char] 92 + $rest }
    return $unc
}

try {
    $sourceDirectory = ($env:PSD_SOURCE_DIR).TrimEnd([char] 92)
    if ([string]::IsNullOrWhiteSpace($sourceDirectory)) {
        throw '無法判斷 BAT 所在資料夾。'
    }

    if ($sourceDirectory.StartsWith('\\')) {
        $uncDirectory = $sourceDirectory
    } elseif ($sourceDirectory -match '^[A-Za-z]:\\') {
        $drive = $sourceDirectory.Substring(0, 2)
        $mappedDrives = (New-Object -ComObject WScript.Network).EnumNetworkDrives()
        $ProviderName = $null
        for ($index = 0; $index -lt $mappedDrives.Count(); $index += 2) {
            if ([string]::Equals([string] $mappedDrives.Item($index), $drive,
                    [StringComparison]::OrdinalIgnoreCase)) {
                $ProviderName = [string] $mappedDrives.Item($index + 1)
                break
            }
        }
        if ([string]::IsNullOrWhiteSpace($ProviderName) -or
                -not $ProviderName.StartsWith('\\')) {
            # 不是映射網路磁碟：可能是管理者直接在伺服器本機執行，
            # 改用 Win32_Share 反查該路徑是否落在某個分享底下。
            $uncDirectory = Resolve-LocalShare $sourceDirectory
            if ([string]::IsNullOrWhiteSpace($uncDirectory)) {
                throw $notNetworkMessage
            }
        } else {
            $uncDirectory = $ProviderName.TrimEnd([char] 92) +
                $sourceDirectory.Substring(2)
        }
    } else {
        throw $notNetworkMessage
    }

    $uncDirectory = $uncDirectory.TrimEnd([char] 92)
    if ($uncDirectory.Contains('%')) {
        throw '資料夾名稱不可包含 %，請移除後重新執行 BAT。'
    }
    if ($uncDirectory -notmatch '^\\\\[^\\]+\\[^\\]+') {
        throw 'BAT 必須放在 SMB 分享底下才能建立共用捷徑。'
    }
    # 放在分享根目錄（\\伺服器\分享）時沒有可用的上一層，捷徑就建在同一層；
    # 放在內層資料夾時維持既有行為：建在上一層，使用者不必進到內層。
    $atShareRoot = ($uncDirectory -notmatch '^\\\\[^\\]+\\[^\\]+\\.+$')

    $fullExe = Join-Path $uncDirectory 'Police-Document-Manager.exe'
    $entryExe = Join-Path $uncDirectory 'Police-Entry-Manager.exe'
    $database = Join-Path $uncDirectory 'dbfile.db'
    $missing = New-Object System.Collections.Generic.List[string]
    foreach ($requiredPath in @($fullExe, $entryExe, $database)) {
        if (-not (Test-Path -LiteralPath $requiredPath -PathType Leaf)) {
            $missing.Add([IO.Path]::GetFileName($requiredPath))
        }
    }
    if ($missing.Count -gt 0) {
        throw ('找不到必要檔案：' + ($missing -join ', ') +
            '。請確認兩支 EXE、dbfile.db 和 BAT 都在同一個資料夾。')
    }

    if ($atShareRoot) {
        $parentDirectory = $uncDirectory
    } else {
        $parentDirectory = Split-Path -Parent $uncDirectory
    }
    if ([string]::IsNullOrWhiteSpace($parentDirectory) -or
            -not (Test-Path -LiteralPath $parentDirectory -PathType Container)) {
        throw '找不到要建立捷徑的資料夾。'
    }

    # 捷徑名稱帶資料夾名稱：舊年度資料夾與本年度放在同一層時，各自的捷徑不會互相覆蓋。
    # ⚠️ 不可用 Split-Path -Leaf：Windows PowerShell 5.1 對 \\srv\share 會回空字串。
    $folderName = $uncDirectory.TrimEnd([char] 92).Split([char] 92)[-1]
    if ([string]::IsNullOrWhiteSpace($folderName)) {
        throw '無法取得資料夾名稱。'
    }
    $batPath = Join-Path $uncDirectory ([IO.Path]::GetFileName($env:PSD_BAT_FILE))
    $shortcuts = @(
        @{ Name = '公文收發管理系統'; Exe = $fullExe; Mode = 'full' },
        @{ Name = '公文快速登錄系統'; Exe = $entryExe; Mode = 'entry' }
    )
    foreach ($item in $shortcuts) {
        $item.Destination = Join-Path $parentDirectory ($item.Name + '（' + $folderName + '）.lnk')
        if ((Test-Path -LiteralPath $item.Destination) -and
                -not (Test-Path -LiteralPath $item.Destination -PathType Leaf)) {
            throw ([IO.Path]::GetFileName($item.Destination) +
                ' 已被資料夾或其他非檔案項目占用，請先移除。')
        }
    }

    # 捷徑執行本 BAT（最小化），由它把 exe 複製到本機後啟動；不設工作目錄，BAT 不依賴它。
    # 圖示取本機複本（位置須與 :LAUNCH 的 DST 一致）：指向網路上的 exe 時，伺服器本機建的捷徑
    # 會被存成 \\%COMPUTERNAME%\…，或以 IP 連線時，檔案總管都顯示空白。各電腦第一次啟動前是空白。
    $localDirectory = Join-Path $env:ProgramData 'PoliceDocSys'
    $shell = New-Object -ComObject WScript.Shell
    foreach ($item in $shortcuts) {
        $shortcut = $shell.CreateShortcut($item.Destination)
        $shortcut.TargetPath = $batPath
        $shortcut.Arguments = $item.Mode
        $shortcut.WindowStyle = 7
        $shortcut.IconLocation = (Join-Path $localDirectory ([IO.Path]::GetFileName($item.Exe))) + ',0'
        $shortcut.Save()
    }

    # 舊版 BAT 建的固定名稱捷徑直接指向網路上的 exe，留著使用者會繼續點它；
    # 只刪指向本資料夾的，指向別處或讀不出目標的不動。
    $notRemoved = New-Object System.Collections.Generic.List[string]
    foreach ($item in $shortcuts) {
        $oldPath = Join-Path $parentDirectory ($item.Name + '.lnk')
        if (-not (Test-Path -LiteralPath $oldPath -PathType Leaf)) { continue }
        try {
            $oldTarget = [string] $shell.CreateShortcut($oldPath).TargetPath
        } catch {
            continue
        }
        if (-not $oldTarget.Equals($item.Exe, [StringComparison]::OrdinalIgnoreCase)) { continue }
        try {
            Remove-Item -LiteralPath $oldPath -Force
        } catch {
            $notRemoved.Add($item.Name + '.lnk')
        }
    }

    [Console]::WriteLine('捷徑建立完成：' + $parentDirectory)
    if ($notRemoved.Count -gt 0) {
        [Console]::WriteLine('舊捷徑無法刪除，請手動移除：' + ($notRemoved -join '、'))
    }
    exit 0
} catch {
    $detail = $_.Exception.Message
    if ($_.Exception -is [System.UnauthorizedAccessException]) {
        $detail = '沒有寫入權限，無法在該資料夾建立捷徑；請改用對該分享有寫入權限的帳號執行。'
    }
    [Console]::Error.WriteLine('建立捷徑失敗：' + $detail + $retryMessage)
    exit 1
}
