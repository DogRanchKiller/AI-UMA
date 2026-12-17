param([Parameter(Mandatory,ParameterSetName='Batch',Position=0)][string]$Folder,
      [Parameter(Mandatory,ParameterSetName='Stream')][ValidateSet('image','voice')][string]$Kind)
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
Add-Type -AssemblyName System.Speech
$null=[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$null=[Windows.Storage.Streams.IRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime]
$null=[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$awaitMethod=[System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
function Read-Operation($op,[type]$type) {
    $awaitMethod.MakeGenericMethod($type).Invoke($null,@($op)).GetAwaiter().GetResult()
}
function Read-ImageText($stream) {
    try {
        $decoder=Read-Operation ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        if ($decoder.PixelWidth -gt 4096 -or $decoder.PixelHeight -gt 4096) { throw '请裁剪截图' }
        $bitmap=Read-Operation ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        try {
            $ocr=[Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]::new('zh-CN'))
            $result=Read-Operation ($ocr.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
            return $result.Lines.Text -join "`n"
        } finally { $bitmap.Dispose() }
    } finally { $stream.Dispose() }
}
function New-LocalRecognizer {
    $recognizer=[System.Speech.Recognition.SpeechRecognitionEngine]::new([Globalization.CultureInfo]::GetCultureInfo('zh-CN'))
    $grammar=[System.Speech.Recognition.GrammarBuilder]::new()
    $grammar.Culture=$recognizer.RecognizerInfo.Culture
    $digits=[System.Speech.Recognition.Choices]::new([string[]]('零','一','二','三','四','五','六','七','八','九','幺'))
    $grammar.Append('代码')
    $grammar.Append($digits.ToGrammarBuilder(),6,6)
    $grammar.Append([System.Speech.Recognition.Choices]::new([string[]]('买入','卖出')))
    $grammar.Append('价格')
    $grammar.Append($digits.ToGrammarBuilder(),1,4)
    $grammar.Append('点')
    $grammar.Append($digits.ToGrammarBuilder(),2,2)
    $grammar.Append('成交')
    $grammar.Append($digits.ToGrammarBuilder(),1,6)
    $grammar.Append('股')
    $recognizer.LoadGrammar([System.Speech.Recognition.Grammar]::new($grammar))
    return $recognizer
}
$speech=$null
if ($Kind) {
    $buffer=[IO.MemoryStream]::new()
    try {
        [Console]::OpenStandardInput().CopyTo($buffer)
        $buffer.Position=0
        if ($Kind -eq 'voice') {
            $speech=New-LocalRecognizer
            $speech.SetInputToWaveStream($buffer)
            $answer=$speech.Recognize()
            $text=$answer.Text
            if ($speech.Recognize()) { $text='' }
        } else {
            $text=Read-ImageText ([System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($buffer))
        }
        @{text=$text} | ConvertTo-Json -Compress
    } finally {
        if ($speech) { $speech.Dispose() }
        $buffer.Dispose()
    }
    return
}
Get-ChildItem -LiteralPath $Folder -File | Where-Object Extension -In '.png','.jpg','.jpeg','.wav' | ForEach-Object {
    $item=$_
    $confidence=$null
    $errorType=$null
    try {
        if ($item.Extension -eq '.wav') {
            if (!$speech) { $speech=New-LocalRecognizer }
            $speech.SetInputToWaveFile($item.FullName)
            $answer=$speech.Recognize()
            $speech.SetInputToNull()
            $text=$answer.Text
            $confidence=$answer.Confidence
        } else {
            $f=Read-Operation ([Windows.Storage.StorageFile]::GetFileFromPathAsync($item.FullName)) ([Windows.Storage.StorageFile])
            $text=Read-ImageText (Read-Operation ($f.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream]))
        }
    } catch { $text=''; $errorType=$_.Exception.Message }
    @{file=$item.Name;text=$text;confidence=$confidence;error=$errorType} | ConvertTo-Json -Compress
}
if ($speech) { $speech.Dispose() }
