param(
    [Parameter(Mandatory)][string] $Unsigned,
    [Parameter(Mandatory)][string] $VendoredDlls
)

$ErrorActionPreference = 'Stop'
foreach ($file in (Get-ChildItem -LiteralPath $Unsigned -File -Recurse -Force)) {
    $signature = Get-AuthenticodeSignature -LiteralPath $file.FullName
    if ($signature.Status -ne 'NotSigned') {
        throw "Expected unsigned signing input: $($file.FullName) ($($signature.Status))"
    }
}

foreach ($file in (Get-ChildItem -LiteralPath $VendoredDlls -File -Force)) {
    $signature = Get-AuthenticodeSignature -LiteralPath $file.FullName
    if ($signature.Status -ne 'Valid' -or $signature.SignatureType -ne 'Authenticode' -or
        $null -eq $signature.TimeStamperCertificate) {
        throw "Expected a valid, timestamped Authenticode signature: $($file.FullName)"
    }
}
