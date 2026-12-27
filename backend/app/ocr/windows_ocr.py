"""Windows OCR 桥接：调用系统自带 Windows.Media.Ocr（离线、私有、零外部依赖）

低置信度结果标记 needs_review=true（SPEC 阶段四：低置信度人工提示）。
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

# PowerShell 桥接脚本：读图片 → Windows OCR → JSON 输出
_PS_SCRIPT = r"""
param([string]$ImagePath)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.StorageFile,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null

$null = [Windows.Storage.StorageFile]::GetFileFromPathAsync($ImagePath).AwaitOperation()
$stream = [Windows.Storage.StorageFile]::GetFileFromPathAsync($ImagePath).AwaitOperation()
$file = [Windows.Storage.StorageFile]::GetFileFromPathAsync($ImagePath).AwaitOperation()
$decoder = [Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream).AwaitOperation()
$bitmap = $decoder.GetSoftwareBitmapAsync().AwaitOperation()
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { Write-Output '{"error": "no_ocr_engine"}'; exit }
$result = $engine.RecognizeAsync($bitmap).AwaitOperation()
$lines = @()
foreach ($line in $result.Lines) { $lines += $line.Text }
@{ text = ($lines -join "`n"); language = $engine.RecognizerLanguage.LanguageTag; lineCount = $lines.Count } | ConvertTo-Json -Compress
"""

# AwaitOperation 扩展（IAsyncOperation → Task 桥）
_HELPER = r"""
using System;
using System.Threading.Tasks;
public static class WinRTHelper {
    public static T AwaitOperation<T>(this Windows.Foundation.IAsyncOperation<T> op) {
        return AsTask(op).GetAwaiter().GetResult();
    }
    public static Task<T> AsTask<T>(this Windows.Foundation.IAsyncOperation<T> op) {
        var tcs = new TaskCompletionSource<T>();
        op.Completed = (info, status) => {
            if (status == Windows.Foundation.AsyncStatus.Completed) tcs.SetResult(op.GetResults());
            else tcs.SetException(new InvalidOperationException("WinRT async failed: " + status));
        };
        return tcs.Task;
    }
}
"""


def _get_helper_dir() -> Path:
    d = Path(tempfile.gettempdir()) / "zjl_ocr_helper"
    d.mkdir(exist_ok=True)
    cs = d / "WinRTHelper.cs"
    if not cs.exists():
        cs.write_text(_HELPER, encoding="utf-8")
    return d


def windows_ocr(image_path: str) -> dict:
    """调用 Windows OCR 识别图片文字。返回 {text, language, confidence, needs_review}"""
    ps = """
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.StorageFile,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
$imgPath = '%s'
try {
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($imgPath)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { Write-Output '{"error":"no_ocr_engine","needs_review":true}'; exit }
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
$lines = @()
foreach ($line in $result.Lines) { $lines += $line.Text }
$maxScore = ($result.Lines | Measure-Object -Property MaxLineScore -Maximum).Maximum
@{ text = ($lines -join "`n"); language = $engine.RecognizerLanguage.LanguageTag; maxLineScore = $maxScore } | ConvertTo-Json -Compress | Out-File -FilePath '%s' -Encoding utf8
} catch {
@{ text = ""; error = $_.Exception.Message; needs_review = true } | ConvertTo-Json -Compress | Out-File -FilePath '%s' -Encoding utf8
}
""" % (
        image_path,
        str(Path(tempfile.gettempdir()) / "zjl_ocr_out.json"),
        str(Path(tempfile.gettempdir()) / "zjl_ocr_out.json"),
    )
    ps_file = Path(tempfile.gettempdir()) / f"zjl_ocr_{abs(hash(image_path)) % 99999}.ps1"
    ps_file.write_text("[Console]::OutputEncoding = [System.Text.Encoding]" + chr(10) + ps, encoding="utf-8-sig")
    try:
        out = subprocess.run(  # noqa: S603 固定参数列表，无 shell
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_file)],  # noqa: S607
            capture_output=True,
            timeout=120,
        )
        out_path = Path(tempfile.gettempdir()) / "zjl_ocr_out.json"
        if not out_path.exists():
            return {
                "text": "",
                "error": (out.stderr or b"").decode("utf-8", errors="replace")[-300:],
                "needs_review": True,
            }
        data = json.loads(out_path.read_text(encoding="utf-8-sig"))
        out_path.unlink(missing_ok=True)
        if "error" in data:
            return {**data, "needs_review": True}
        max_score = data.get("maxLineScore") or 0
        return {
            "text": data.get("text", ""),
            "language": data.get("language", ""),
            "confidence": round(float(max_score), 3),
            "needs_review": max_score < 0.6,
            "provider": "windows_ocr",
        }
    finally:
        ps_file.unlink(missing_ok=True)


if __name__ == "__main__":
    import sys

    result = windows_ocr(sys.argv[1])
    print(json.dumps(result, ensure_ascii=False, indent=2))
