# OmniRoute Model Scanner

This folder contains a read-only script that lists models exposed by your OmniRoute instance and groups them by provider. It uses OmniRoute's `/v1/models` endpoint; it does not enumerate models hidden from or unavailable through your configured providers.

## Run from the project root in PowerShell

1. Make sure OmniRoute is running. The default local URL is `http://localhost:20128`.
2. Open PowerShell in the project root:

   ```powershell
   cd "D:\NiftyScanner\STOCK_SWING_V1_updated"
   ```

3. If your OmniRoute API requires authentication, the script uses `OMNIROUTE_API_KEY` or `ANTHROPIC_AUTH_TOKEN` if already set in the current PowerShell session. Otherwise it prompts for the API key with hidden input. The key is not written to a file. To set it manually, use:

   ```powershell
   $secureKey = Read-Host "OmniRoute API key" -AsSecureString
   $env:OMNIROUTE_API_KEY = [System.Net.NetworkCredential]::new("", $secureKey).Password
   ```

4. Run the scanner using the project virtual environment:

   ```powershell
   .\.venv-1\Scripts\python.exe .\omniroute_model_scanner\scan_omniroute_models.py --output .\omniroute_model_scanner\omniroute_models.json
   ```

   If your virtual environment is named `.venv`, use `.\.venv\Scripts\python.exe` instead.

5. The script prints provider groups and model IDs in the terminal. The optional JSON file is saved at `omniroute_model_scanner\omniroute_models.json`.
6. If you set the environment variable manually, clear it from this PowerShell session when finished:

   ```powershell
   Remove-Item Env:OMNIROUTE_API_KEY -ErrorAction SilentlyContinue
   ```

For a non-default server address, add `--base-url "http://your-host:port"` or set `$env:OMNIROUTE_BASE_URL` before running. If you receive HTTP 401, verify the API key. If the connection is refused, check that OmniRoute is running and confirm its URL.
