Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like '*TALE-GUI*app.py*' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
