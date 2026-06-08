# stop-ai.ps1 — unload the local AI and free the GPU VRAM.
$p = Get-Process llama-server -ErrorAction SilentlyContinue
if ($p) {
    $p | Stop-Process -Force
    Write-Host "AI stopped. GPU VRAM freed." -ForegroundColor Green
} else {
    Write-Host "AI was not running." -ForegroundColor Yellow
}
