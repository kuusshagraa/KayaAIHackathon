$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$projectPython = Join-Path $projectRoot '.venv\Scripts\python.exe'
Set-Location -LiteralPath $projectRoot
if (-not (Test-Path -LiteralPath $projectPython)) {
    throw 'Create .venv and install dependencies first; see README.md.'
}
& $projectPython -m streamlit run app.py --server.address 127.0.0.1 --server.port 8501
