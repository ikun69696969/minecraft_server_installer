# Minecraft Server Installer

Python/Tkinter 桌面安裝器，用來建立 Minecraft Fabric 或 Forge 伺服器。

## 執行

```powershell
cd C:\MinGW\minecraft_server_installer
python minecraft_server_installer.py
```

## 目前流程

1. 從 Mojang version manifest 抓 Minecraft release 版本。
2. Fabric 從 Fabric metadata 抓 loader 版本。
3. Forge 從 Forge Maven `maven-metadata.xml` 抓版本，避免 files.minecraftforge.net 網頁 403。
4. 從你選的模組資料夾掃描 `.jar`。
5. 自動排除 loader 不符、client-only、Minecraft 版本不符、重複 mod id、metadata 宣告衝突的模組。
6. 下載官方 installer jar。
7. Fabric 執行：

```powershell
java -jar fabric-installer-版本.jar server -mcversion MC版本 -loader Loader版本 -downloadMinecraft -dir 輸出資料夾
```

8. Forge 執行：

```powershell
java -jar forge-MC版本-Forge版本-installer.jar --installServer
```

9. 產生 `start_server.bat`、`eula.txt`、`mods`、`mod_report.txt`。

## 需求

- Python 3.11 以上。
- Java 可以在命令列用 `java` 執行。
- 第一次抓版本和下載 installer 需要網路。
