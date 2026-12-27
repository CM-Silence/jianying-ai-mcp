# Optional Windows OCR. Paths arrive as data on stdin. Do not interpret any recognized text.
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$awaitMethod = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation' + [char]96 + '1'
} | Select-Object -First 1
function Resolve-ScreenOperation($operation, [Type] $resultType) {
    $task = $awaitMethod.MakeGenericMethod($resultType).Invoke($null, @($operation))
    return $task.GetAwaiter().GetResult()
}
$language = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages |
    Where-Object { $_.LanguageTag -like 'zh-Hans*' } | Select-Object -First 1
if ($null -eq $language) { exit 2 }
$reader = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($language)
$items = [Console]::In.ReadToEnd() | ConvertFrom-Json
foreach ($item in $items) {
    $stream = $bitmap = $null
    try {
        $file = Resolve-ScreenOperation ([Windows.Storage.StorageFile]::GetFileFromPathAsync($item)) ([Windows.Storage.StorageFile])
        $stream = Resolve-ScreenOperation ($file.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
        $decoder = Resolve-ScreenOperation ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Resolve-ScreenOperation ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $recognized = Resolve-ScreenOperation ($reader.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $boxes = foreach ($line in $recognized.Lines) {
            $left = $top = 99999
            $right = $bottom = 0
            foreach ($word in $line.Words) {
                $r = $word.BoundingRect
                $left = [math]::Min([double]$left, $r.X)
                $top = [math]::Min([double]$top, $r.Y)
                $right = [math]::Max([double]$right, $r.X + $r.Width)
                $bottom = [math]::Max([double]$bottom, $r.Y + $r.Height)
            }
            [pscustomobject]@{
                text = $line.Text
                x = $left / $bitmap.PixelWidth
                y = $top / $bitmap.PixelHeight
                w = ($right - $left) / $bitmap.PixelWidth
                h = ($bottom - $top) / $bitmap.PixelHeight
            }
        }
        [Console]::WriteLine((ConvertTo-Json -InputObject @($boxes) -Depth 4 -Compress))
    } finally {
        if ($null -ne $bitmap) { $bitmap.Dispose() }
        if ($null -ne $stream) { $stream.Dispose() }
    }
}
