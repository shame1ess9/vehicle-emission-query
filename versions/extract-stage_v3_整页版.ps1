param([string]$ImagePath = (Join-Path $PSScriptRoot 'result-preview.png'))
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.Streams.InMemoryRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.DataWriter,Windows.Storage.Streams,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine,Windows.Media.Ocr,ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrResult,Windows.Media.Ocr,ContentType=WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq ('IAsyncOperation' + [char]96 + '1') } | Select-Object -First 1
function Read-Operation($operation, $resultType) {
  $task = $asTask.MakeGenericMethod($resultType).Invoke($null, @($operation))
  $task.GetAwaiter().GetResult()
}
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]::new('en-US'))
$stream = [Windows.Storage.Streams.InMemoryRandomAccessStream]::new()
$writer = [Windows.Storage.Streams.DataWriter]::new($stream)

if ($null -eq $engine) { throw 'Windows OCR needs the en-US recognition language.' }
Add-Type -AssemblyName System.Drawing
$source = [System.Drawing.Bitmap]::new((Resolve-Path -LiteralPath $ImagePath).Path)
if ($source.Width -ne 1280 -or $source.Height -ne 720) { throw 'Expected a 1280 x 720 query result screenshot.' }
# OCR the whole page (cropping a small region makes the en-US OCR return empty)
$buffer = [IO.MemoryStream]::new()
$source.Save($buffer, [System.Drawing.Imaging.ImageFormat]::Png)

$writer.WriteBytes($buffer.ToArray())
$null = Read-Operation ($writer.StoreAsync()) ([uint32])
$null = $writer.DetachStream()
$stream.Seek(0)
$decoder = Read-Operation ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Read-Operation ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$result = Read-Operation ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])

$best = $null
$bestDist = 99999
foreach ($line in $result.Lines) {
  $firstWord = $null
  foreach ($w in $line.Words) { $firstWord = $w; break }
  if ($null -eq $firstWord) { continue }
  $rect = $firstWord.BoundingRect
  # 排放阶段那一行大约在 x 900~1050、y 320~380
  $dx = [Math]::Abs($rect.X - 946.0)
  $dy = [Math]::Abs($rect.Y - 346.0)
  $dist = $dx + $dy
  if ($dist -gt 150) { continue }
  $text = $line.Text.Normalize([Text.NormalizationForm]::FormKC) -replace '\s', ''
  $text = $text -replace 'l', 'I'
  $roman = ($text -replace '[^VI]', '')
  if ($roman -match '^(VI[AB]?|IV|III|II|V|I)$') {
    if ($dist -lt $bestDist) { $bestDist = $dist; $best = $roman }
  }
}
if ($null -ne $best) {
  Write-Output (('{0}{1}' -f [char]0x56FD, $best))
} else {
  $all = ($result.Lines | ForEach-Object { $_.Text }) -join ' | '
  throw "Emission stage could not be read reliably. OCR text: $all"
}
