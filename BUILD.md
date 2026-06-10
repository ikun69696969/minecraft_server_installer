# Build

打包成單一 Windows exe：

```powershell
python -m pip install pyinstaller
python -m PyInstaller --onefile --windowed --name MinecraftServerInstaller minecraft_server_installer.py
```

輸出檔案：

```text
dist\MinecraftServerInstaller.exe
```
