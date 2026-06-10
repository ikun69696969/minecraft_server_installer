# Minecraft Server Installer

Python/Tkinter 桌面安裝器，用來建立 Minecraft Fabric 或 Forge 伺服器。

## 功能

- 抓取 Minecraft release 版本清單。
- 選擇 Fabric 或 Forge loader 版本。
- 從資料夾掃描 `.jar` 模組。
- 自動排除 loader 不符、client-only、Minecraft 版本不符、重複 mod id、metadata 宣告衝突的模組。
- 下載官方 Fabric 或 Forge installer jar。
- 使用官方 installer 的 server 模式產生伺服器檔案。
- 產生 `start_server.bat`、`eula.txt`、`mods`、`mod_report.txt`。

## 執行原始碼

```powershell
cd C:\MinGW\minecraft_server_installer
python minecraft_server_installer.py
```

## 使用 exe

已打包版本在：

```text
dist\MinecraftServerInstaller.exe
```

## 打包

```powershell
python -m pip install pyinstaller
python -m PyInstaller --onefile --windowed --name MinecraftServerInstaller minecraft_server_installer.py
```

## 安裝流程

Fabric 會執行：

```powershell
java -jar fabric-installer-版本.jar server -mcversion MC版本 -loader Loader版本 -downloadMinecraft -dir 輸出資料夾
```

Forge 會執行：

```powershell
java -jar forge-MC版本-Forge版本-installer.jar --installServer
```

## 需求

- Python 3.11 以上。
- Java 可以在命令列用 `java` 執行。
- 第一次抓版本和下載 installer 需要網路。
