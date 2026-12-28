# start-ai.ps1 — load the local AI (llama.cpp) onto the GPU and serve the chat UI.
#
# Configure for your machine: set the variables below in .env or as environment
# variables (which win over .env), or edit the defaults. See README → "Running the local AI".
#   LLAMA_SERVER  full path to llama-server.exe (Vulkan build)
#   LLAMA_MODEL   full path to the .gguf model file
#   LLM_PORT      host port (8080 is llama.cpp's default; 8081 here because a
#                 native Apache holds 8080 — keep this in sync with LLM_BASE_URL in .env)
#   LLM_DEVICE    Vulkan device to use (Vulkan0 = first GPU; run
#                 `llama-server --list-devices` to see your devices)

# Read this script's settings from the project's .env, if present.
$EnvFile = Join-Path $PSScriptRoot "..\.env"
if (Test-Path $EnvFile) {
    foreach ($line in Get-Content $EnvFile) {
        if ($line -match '^\s*(LLAMA_SERVER|LLAMA_MODEL|LLM_PORT|LLM_DEVICE)\s*=\s*(.+?)\s*$') {
            $name = $Matches[1]
            $value = $Matches[2].Trim('"', "'")
            if (-not [Environment]::GetEnvironmentVariable($name)) {
                [Environment]::SetEnvironmentVariable($name, $value)
            }
        }
    }
}

$Server = if ($env:LLAMA_SERVER) { $env:LLAMA_SERVER } else { "C:\llamacpp\llama-server.exe" }
$Model  = if ($env:LLAMA_MODEL)  { $env:LLAMA_MODEL }  else { "C:\llamacpp\models\Qwen2.5-14B-Instruct-Q4_K_M.gguf" }
$Port   = if ($env:LLM_PORT)     { $env:LLM_PORT }     else { "8081" }
$Device = if ($env:LLM_DEVICE)   { $env:LLM_DEVICE }   else { "Vulkan0" }

if (-not (Test-Path $Server)) {
    Write-Host "llama-server not found at '$Server'." -ForegroundColor Red
    Write-Host "Set LLAMA_SERVER in .env or as an environment variable." -ForegroundColor Yellow
    exit 1
}
if (-not (Test-Path $Model)) {
    Write-Host "Model not found at '$Model'." -ForegroundColor Red
    Write-Host "Set LLAMA_MODEL in .env or as an environment variable." -ForegroundColor Yellow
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
