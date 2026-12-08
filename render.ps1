param([switch]$Probe)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
try {
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,WindowsBase
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class JyDesktop {
 [DllImport("UIAutomationCore.dll")] public static extern int UiaGetPropertyValue(IntPtr node,int id,[MarshalAs(UnmanagedType.Struct)] out object result);
 [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hwnd);
 [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
 [DllImport("user32.dll")] public static extern bool SetCursorPos(int x,int y);
 [DllImport("user32.dll")] public static extern void mouse_event(uint flags,uint x,uint y,uint data,UIntPtr extra);
 [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
}
"@
[void][JyDesktop]::SetProcessDPIAware()
$nodeField = [System.Windows.Automation.AutomationElement].GetField('_hnode','Instance,NonPublic')
$desktop = [System.Windows.Automation.AutomationElement]::RootElement
$all = [System.Windows.Automation.Condition]::TrueCondition
$walker = [System.Windows.Automation.TreeWalker]::RawViewWalker
function Description($item) {
    if (!$item) { return '' }
    $value = $null
    $handle = $nodeField.GetValue($item)
    $hr = [JyDesktop]::UiaGetPropertyValue($handle.DangerousGetHandle(),30159,[ref]$value)
    if ($hr -eq 0 -and $value -is [string]) { return $value }
    return ''
}
function Window($kind) {
    foreach ($w in $desktop.FindAll('Children',$all)) {
        if ($w.Current.Name -ne '剪映专业版') { continue }
        $process = Get-Process -Id $w.Current.ProcessId -ErrorAction SilentlyContinue
        if (!$process -or $process.ProcessName -ne 'JianyingPro') { continue }
        if ($w.Current.ClassName -like "*$kind*") { return $w }
    }
}
function Find-Control($scope,$label) {
    if (!$scope) { return }
    foreach ($e in $scope.FindAll('Descendants',$all)) {
        if ((Description $e) -ceq $label) { return $e }
    }
}
function Wait-For($probe,$message,$seconds=35) {
    $until = [DateTime]::UtcNow.AddSeconds($seconds)
    do {
        $obj = & $probe
        if ($null -ne $obj) { return $obj }
        Start-Sleep -Milliseconds 600
    } while ([DateTime]::UtcNow -lt $until)
    throw $message
}
function Press($element,$window) {
    if (!$element) { throw '剪映控件不可用' }
    $hwnd = [IntPtr]$window.Current.NativeWindowHandle
    [void][JyDesktop]::SetForegroundWindow($hwnd)
    Start-Sleep -Milliseconds 180
    $fg = [JyDesktop]::GetForegroundWindow()
    $owner = [System.Windows.Automation.AutomationElement]::FromHandle($fg)
    if ($owner.Current.ProcessId -ne $window.Current.ProcessId) { throw '剪映未获前台焦点，请切换到剪映后重试' }
    $r = $element.Current.BoundingRectangle
    if ($r.IsEmpty -or $element.Current.IsOffscreen) { throw '控件不在可见区域，请在剪映首页滚动到目标草稿后重试' }
    $x = [int]($r.X+$r.Width/2)
    $y = [int]($r.Y+$r.Height/2)
    $hit = [System.Windows.Automation.AutomationElement]::FromPoint([Windows.Point]::new($x,$y))
    if ($hit.Current.ProcessId -ne $window.Current.ProcessId) { throw '剪映窗口被遮挡' }
    [void][JyDesktop]::SetCursorPos($x,$y)
    [JyDesktop]::mouse_event(2,0,0,0,[UIntPtr]::Zero)
    [JyDesktop]::mouse_event(4,0,0,0,[UIntPtr]::Zero)
}
if ($Probe) {
    if (Window 'HomePage') { [Console]::WriteLine('已识别剪映首页，可选择一集试导') }
    elseif (Window 'MainWindow') { [Console]::WriteLine('已识别编辑器，请保存并返回草稿首页') }
    elseif (Get-Process -Name JianyingPro -ErrorAction SilentlyContinue) { [Console]::WriteLine('检测到剪映进程，但未识别首页；请展开主窗口并关闭弹窗') }
    else { [Console]::WriteLine('未检测到剪映进程，请打开剪映专业版并停在草稿首页') }
    exit 0
}
if (!(Window 'HomePage') -and !(Window 'MainWindow')) {
    if (!(Test-Path -LiteralPath $env:JY_APP -PathType Leaf)) { throw '未找到剪映，请在设置中选择 JianyingPro.exe' }
    Start-Process -FilePath $env:JY_APP
}
try {
    $home = Wait-For { Window 'HomePage' } '请先将剪映切到首页，关闭弹窗，再重试此集'
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 20
}
$title = Find-Control $home ("HomePageDraftTitle:" + $env:JY_TITLE)
if (!$title) { throw '首页未找到该名称的草稿，请确认当前草稿库及可见草稿名称' }
Press ($walker.GetParent($title)) $home
$edit = Wait-For { Window 'MainWindow' } '未能打开编辑器，检查草稿素材或剪映版本'
$export = Wait-For { Find-Control $edit 'MainWindowTitleBarExportBtn' } '找不到剪映导出按钮'
Press $export $edit
function Panel {
    $dialog = $edit.FindFirst('Descendants',[System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::NameProperty,'导出'))
    if ($dialog -and $dialog.Current.ControlType.ProgrammaticName -eq 'ControlType.Window') { return $dialog }
    return $edit
}
$pathLabel = Wait-For { Find-Control (Panel) 'ExportPath' } '读取导出位置失败，请检查剪映导出弹窗'
$sibling = $walker.GetNextSibling($pathLabel)
$nativePath = Description $sibling
if (![IO.Path]::IsPathRooted($nativePath) -or [IO.Path]::GetExtension($nativePath) -ine '.mp4') { throw '无法确认 MP4 输出路径，请在剪映中选择 MP4 格式' }
if (Test-Path -LiteralPath $nativePath) { throw "剪映默认输出已有同名文件，请调整剪映导出名称或目录：$nativePath" }
foreach ($setting in @(@('ExportSharpnessInput',$env:JY_RES),@('FrameRateInput',$env:JY_FPS))) {
    if ($setting[1]) {
        Press (Find-Control (Panel) $setting[0]) $edit
        $choice = Wait-For { Find-Control (Panel) $setting[1] } "找不到选项 $($setting[1])" 5
        Press $choice $edit
    }
}
Press (Find-Control (Panel) 'ExportOkBtn') $edit
$done = Wait-For { Find-Control (Panel) 'ExportSucceedCloseBtn' } '等待渲染超时' 7200
Press $done $edit
if (!(Test-Path -LiteralPath $nativePath -PathType Leaf)) { throw '剪映报告完成，但找不到输出文件' }
# Wait for a non-empty, stable file and hold a read handle that excludes writers during copying.
$deadline = [DateTime]::UtcNow.AddSeconds(30)
$previous = -1
$stream = $null
do {
    try {
        $length = (Get-Item -LiteralPath $nativePath).Length
        if ($length -gt 0 -and $length -eq $previous) {
            $stream = [IO.File]::Open($nativePath,'Open','Read','Read')
        }
        $previous = $length
    } catch [IO.IOException] {}
    if (!$stream) { Start-Sleep -Milliseconds 500 }
} while (!$stream -and [DateTime]::UtcNow -lt $deadline)
if (!$stream) { throw '成片仍在写入或被占用，请等待剪映完成后重试' }
try {
    $out = [IO.File]::Open($env:JY_DEST,'CreateNew','Write','None')
    try { $stream.CopyTo($out) } finally { $out.Dispose() }
} finally { $stream.Dispose() }
$buttons = @($edit.FindAll('Children',$all) | Where-Object { $_.Current.ClassName -eq 'TitleBarButton' })
if ($buttons.Count -ge 3) { Press $buttons[2] $edit }
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}

