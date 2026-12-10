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

$subjects = @(
    'CN=Microsoft Windows Software Compatibility Publisher, O=Microsoft Corporation, L=Redmond, S=Washington, C=US'
    'CN=Microsoft Corporation, O=Microsoft Corporation, L=Redmond, S=Washington, C=US'
)
foreach ($file in (Get-ChildItem -LiteralPath $VendoredDlls -File -Force)) {
    $signature = Get-AuthenticodeSignature -LiteralPath $file.FullName
    if ($signature.Status -ne 'Valid' -or $signature.SignatureType -ne 'Authenticode' -or
        $null -eq $signature.TimeStamperCertificate -or $signature.SignerCertificate.Subject -notin $subjects) {
        throw "Expected a timestamped Microsoft signature: $($file.FullName)"
    }
}
