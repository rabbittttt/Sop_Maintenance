param([string]$PythonPath)
$ErrorActionPreference = 'Stop'
$env:PYTHONIOENCODING = 'utf-8'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$sopRoot = $PSScriptRoot
$sopWorkspace = Get-Item -LiteralPath $sopRoot
while ($sopWorkspace -and $sopWorkspace.Name -ine 'Project') { $sopWorkspace = $sopWorkspace.Parent }
if (-not $sopWorkspace) { throw '找不到 Project 工作区。请将 SOP 项目放在 Project 目录下，再启动工作台。' }
$sopEnvironment = Join-Path $sopWorkspace.FullName '.venv'
$sopPythonSuffix = if ([Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT) { 'Scripts\python.exe' } else { 'bin/python' }
$sopEnvironmentPython = Join-Path $sopEnvironment $sopPythonSuffix
if ($PythonPath) {
    if (-not [IO.Path]::IsPathRooted($PythonPath)) { $PythonPath = Join-Path $sopRoot $PythonPath }
    if (-not (Test-Path -LiteralPath $PythonPath -PathType Leaf)) { throw "Python 不存在：$PythonPath" }
}
$sopProbe = "import json,sys; sys.version_info >= (3,11) or sys.exit('Project shared environment requires Python 3.11+'); print(json.dumps({'executable':sys.executable,'prefix':sys.prefix},ensure_ascii=True))"
# 仅首次建环境时探测基础解释器。已有共享环境始终独立校验。
function Find-BasePython([string]$ExplicitPath, [string]$ProbeCode) {
    $names = if ($ExplicitPath) { @($ExplicitPath) }
             elseif ([Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT) { 'py', 'python', 'python3' }
             else { 'python3', 'python' }
    foreach ($name in $names) {
        $arguments = @()
        if ($ExplicitPath) {
            $paths = @($ExplicitPath)
        } else {
            if ($name -eq 'py') { $arguments = @('-3') }
            $paths = Get-Command $name -CommandType Application -All -ErrorAction SilentlyContinue |
                Select-Object -ExpandProperty Source -Unique
        }
        foreach ($path in $paths) {
            if (-not $ExplicitPath -and $path -match '\\Microsoft\\WindowsApps\\python3?\.exe$') { continue }
            try {
                $output = & $path @arguments -I -X utf8 -c $ProbeCode 2>$null
                if ($LASTEXITCODE -eq 0) {
                    $executable = ($output | ConvertFrom-Json).executable
                    if ($executable -and (Test-Path -LiteralPath $executable -PathType Leaf)) { return $executable }
                }
            } catch {
                Write-Verbose "无法探测 $path，$($_.Exception.Message)"
            }
        }
    }
    if ($ExplicitPath) { throw "指定的基础 Python 无法运行或版本低于 3.11：$ExplicitPath" }
    throw '找不到可运行的 Python 3.11+。请安装 Python 或使用 -PythonPath 指定基础解释器。'
}

if (-not (Test-Path -LiteralPath $sopEnvironment)) {
    $sopBasePython = Find-BasePython $PythonPath $sopProbe
    & $sopBasePython -m venv $sopEnvironment
    if ($LASTEXITCODE -ne 0) { throw '创建 .venv 失败。请检查 Python 的 venv/ensurepip 组件和项目目录权限。' }
}
if (-not (Test-Path -LiteralPath $sopEnvironmentPython -PathType Leaf)) {
    throw '现有 .venv 不完整。请将旧 .venv 移到项目外保留，再双击启动工作台；不要直接复制其他电脑的环境。'
}
try {
    $sopEnvironmentInfo = & $sopEnvironmentPython -X utf8 -c $sopProbe
    if ($LASTEXITCODE -ne 0) { throw 'Python validation failed.' }
    $sopEnvironmentInfo = $sopEnvironmentInfo | ConvertFrom-Json
    if ([IO.Path]::GetFullPath($sopEnvironmentInfo.prefix).TrimEnd('\', '/') -ine [IO.Path]::GetFullPath($sopEnvironment).TrimEnd('\', '/')) {
        throw 'Python did not activate the shared environment.'
    }
} catch {
    throw '现有 .venv 无法运行。请将旧 .venv 移到项目外保留，再双击启动工作台，在本机重新创建环境。'
}
$env:PATH = (Split-Path -Parent $sopEnvironmentPython) + [IO.Path]::PathSeparator + $env:PATH
$env:VIRTUAL_ENV = $sopEnvironment
# An existing shared environment may have been created without pip.
& $sopEnvironmentPython -X utf8 -c "import importlib.util,sys; sys.exit(0 if importlib.util.find_spec('pip') else 1)"
if ($LASTEXITCODE -ne 0) {
    & $sopEnvironmentPython -m ensurepip --upgrade
    if ($LASTEXITCODE -ne 0) { throw '共享环境缺少 pip 且无法自动准备，请检查 Python 的 ensurepip 组件。' }
}
& $sopEnvironmentPython -m pip install -r (Join-Path $sopRoot 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw '依赖安装失败。请检查包源/网络，或准备本机离线依赖包，再双击启动工作台重试。' }
& $sopEnvironmentPython -X utf8 -c 'import openpyxl'
if ($LASTEXITCODE -ne 0) { throw '环境检查失败，未启动工作台。' }
Write-Host 'Project 共享环境已准备好。'
