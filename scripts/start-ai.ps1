# start-ai.ps1 — load the local AI (llama.cpp) onto the GPU and serve the chat UI.
#
# Configure for your machine: either edit the values below, or set the matching
# environment variables. See README → "Running the local AI".
#   LLAMA_SERVER  full path to llama-server.exe (Vulkan build)
#   LLAMA_MODEL   full path to the .gguf model file
#   LLM_PORT      host port (8080 is llama.cpp's default; 8081 here because a
#                 native Apache holds 8080 — keep this in sync with LLM_BASE_URL in .env)
#   LLM_DEVICE    Vulkan device to use (Vulkan0 = first GPU; run
#                 `llama-server --list-devices` to see your devices)

$Server = if ($env:LLAMA_SERVER) { $env:LLAMA_SERVER } else { "G:\llamacpp\llama-server.exe" }
$Model  = if ($env:LLAMA_MODEL)  { $env:LLAMA_MODEL }  else { "G:\llamacpp\models\Qwen2.5-14B-Instruct-Q4_K_M.gguf" }
$Port   = if ($env:LLM_PORT)     { $env:LLM_PORT }     else { "8081" }
$Device = if ($env:LLM_DEVICE)   { $env:LLM_DEVICE }   else { "Vulkan0" }

if (-not (Test-Path $Server)) {
    Write-Host "llama-server not found at '$Server'." -ForegroundColor Red
    Write-Host "Edit scripts/start-ai.ps1 or set the LLAMA_SERVER environment variable." -ForegroundColor Yellow
    exit 1
}
if (-not (Test-Path $Model)) {
    Write-Host "Model not found at '$Model'." -ForegroundColor Red
    Write-Host "Edit scripts/start-ai.ps1 or set the LLAMA_MODEL environment variable." -ForegroundColor Yellow
    exit 1
}

if (Get-Process llama-server -ErrorAction SilentlyContinue) {
    Write-Host "AI is already running.  Chat UI: http://localhost:$Port" -ForegroundColor Yellow
    return
}

Write-Host "Loading the AI onto the GPU... chat UI will be at http://localhost:$Port" -ForegroundColor Green
# -ngl 99: offload all layers to GPU.  -c 8192: context window.
# -fa on : force Flash Attention (faster attention; default is 'auto').
# -b/-ub : batch sizes for prompt processing (defaults shown; raise -ub to speed
#          prefill at the cost of VRAM).
& $Server -m $Model --host 127.0.0.1 --port $Port --device $Device `
    -ngl 99 -c 8192 -fa on -b 2048 -ub 512
