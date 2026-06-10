from __future__ import annotations

import json
import queue
import re
import shutil
import subprocess
import threading
import time
import tomllib
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from tkinter import BOTH, END, LEFT, RIGHT, X, StringVar, Tk, filedialog, messagebox, ttk


APP_NAME = "Minecraft Server Installer"
MOJANG_MANIFEST = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
FABRIC_META = "https://meta.fabricmc.net/v2"
FABRIC_MAVEN = "https://maven.fabricmc.net/net/fabricmc/fabric-installer"
FORGE_MAVEN = "https://maven.minecraftforge.net/net/minecraftforge/forge"
USER_AGENT = "MinecraftServerInstaller/2.0"


@dataclass
class ModInfo:
    path: Path
    mod_id: str
    name: str
    version: str = ""
    loaders: set[str] = field(default_factory=set)
    minecraft_rules: list[str] = field(default_factory=list)
    conflicts: set[str] = field(default_factory=set)
    client_only: bool = False
    reason: str = ""


def http_get(url: str, timeout: int = 45) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def fetch_json(url: str, timeout: int = 45) -> dict | list:
    return json.loads(http_get(url, timeout).decode("utf-8"))


def download(url: str, target: Path, log) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(target.suffix + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=90) as response, temp.open("wb") as file:
        total = int(response.headers.get("Content-Length", "0") or 0)
        done = 0
        last = 0.0
        while True:
            chunk = response.read(1024 * 256)
            if not chunk:
                break
            file.write(chunk)
            done += len(chunk)
            if total and time.time() - last > 0.5:
                log(f"下載 {target.name}: {done * 100 // total}%")
                last = time.time()
    temp.replace(target)


def simple_version_key(value: str) -> tuple:
    parts = re.findall(r"\d+|[A-Za-z]+", value or "0")
    return tuple(int(part) if part.isdigit() else part.lower() for part in parts)


def compare_versions(left: str, right: str) -> int:
    a = list(simple_version_key(left))
    b = list(simple_version_key(right))
    size = max(len(a), len(b))
    a += [0] * (size - len(a))
    b += [0] * (size - len(b))
    return (a > b) - (a < b)


def rule_matches(rule: str, mc_version: str) -> bool:
    rule = (rule or "").strip()
    if not rule or rule == "*" or mc_version in rule:
        return True

    range_match = re.match(r"^([\[\(])\s*([^,\]\)]*)\s*,\s*([^\]\)]*)\s*([\]\)])$", rule)
    if range_match:
        left_bracket, low, high, right_bracket = range_match.groups()
        if low:
            cmp = compare_versions(mc_version, low)
            if cmp < 0 or (cmp == 0 and left_bracket == "("):
                return False
        if high:
            cmp = compare_versions(mc_version, high)
            if cmp > 0 or (cmp == 0 and right_bracket == ")"):
                return False
        return True

    checks = re.findall(r"(>=|<=|>|<|=|~|\^)?\s*([0-9]+(?:\.[0-9]+){0,3})", rule)
    if not checks:
        return False
    for op, version in checks:
        cmp = compare_versions(mc_version, version)
        if op in ("", "=", "~", "^") and cmp != 0 and not mc_version.startswith(version + "."):
            return False
        if op == ">=" and cmp < 0:
            return False
        if op == "<=" and cmp > 0:
            return False
        if op == ">" and cmp <= 0:
            return False
        if op == "<" and cmp >= 0:
            return False
    return True


def read_fabric_metadata(jar: zipfile.ZipFile, path: Path) -> ModInfo | None:
    try:
        data = json.loads(jar.read("fabric.mod.json").decode("utf-8"))
    except Exception:
        return None

    mod_id = str(data.get("id") or path.stem)
    info = ModInfo(
        path=path,
        mod_id=mod_id,
        name=str(data.get("name") or mod_id),
        version=str(data.get("version") or ""),
        loaders={"fabric"},
        client_only=str(data.get("environment") or "*").lower() == "client",
    )
    depends = data.get("depends") or {}
    conflicts = data.get("conflicts") or {}
    minecraft = depends.get("minecraft") if isinstance(depends, dict) else None
    if isinstance(minecraft, str):
        info.minecraft_rules.append(minecraft)
    elif isinstance(minecraft, list):
        info.minecraft_rules.extend(str(item) for item in minecraft)
    if isinstance(conflicts, dict):
        info.conflicts.update(str(key) for key in conflicts)
    return info


def read_forge_metadata(jar: zipfile.ZipFile, path: Path) -> ModInfo | None:
    toml_name = next((name for name in ("META-INF/mods.toml", "META-INF/neoforge.mods.toml") if name in jar.namelist()), None)
    if not toml_name:
        return None

    text = jar.read(toml_name).decode("utf-8", errors="replace")
    mod_id = None
    name = None
    version = ""
    minecraft_rules = []
    conflicts = set()
    try:
        data = tomllib.loads(text)
        mods = data.get("mods") or []
        if mods:
            first = mods[0]
            mod_id = first.get("modId")
            name = first.get("displayName") or mod_id
            version = str(first.get("version") or "")
        for dep_list in (data.get("dependencies") or {}).values():
            if not isinstance(dep_list, list):
                continue
            for dep in dep_list:
                dep_id = str(dep.get("modId") or "")
                version_range = str(dep.get("versionRange") or "")
                if dep_id == "minecraft" and version_range:
                    minecraft_rules.append(version_range)
                if str(dep.get("ordering") or "").lower() == "conflict" and dep_id:
                    conflicts.add(dep_id)
    except Exception:
        pass

    if not mod_id:
        match = re.search(r'modId\s*=\s*"([^"]+)"', text)
        mod_id = match.group(1) if match else path.stem
    if not name:
        match = re.search(r'displayName\s*=\s*"([^"]+)"', text)
        name = match.group(1) if match else mod_id
    if not version:
        match = re.search(r'version\s*=\s*"([^"]+)"', text)
        version = match.group(1) if match else ""
    for match in re.finditer(r'modId\s*=\s*"minecraft"[\s\S]*?versionRange\s*=\s*"([^"]+)"', text):
        minecraft_rules.append(match.group(1))

    return ModInfo(path=path, mod_id=mod_id, name=name, version=version, loaders={"forge"}, minecraft_rules=minecraft_rules, conflicts=conflicts)


def read_legacy_metadata(jar: zipfile.ZipFile, path: Path) -> ModInfo | None:
    if "mcmod.info" not in jar.namelist():
        return None
    try:
        data = json.loads(jar.read("mcmod.info").decode("utf-8"))
        if isinstance(data, dict):
            data = data.get("modList") or []
        first = data[0] if data else {}
        mod_id = str(first.get("modid") or path.stem)
        return ModInfo(path=path, mod_id=mod_id, name=str(first.get("name") or mod_id), version=str(first.get("version") or ""), loaders={"forge"})
    except Exception:
        return None


def inspect_mod(path: Path) -> ModInfo:
    try:
        with zipfile.ZipFile(path) as jar:
            for reader in (read_fabric_metadata, read_forge_metadata, read_legacy_metadata):
                info = reader(jar, path)
                if info:
                    return info
    except zipfile.BadZipFile:
        pass
    return ModInfo(path=path, mod_id=path.stem.lower(), name=path.stem, reason="不是有效的 jar 模組")


def filter_mods(mod_dir: Path, loader: str, mc_version: str) -> tuple[list[ModInfo], list[ModInfo]]:
    scanned = [inspect_mod(path) for path in sorted(mod_dir.glob("*.jar"))]
    rejected: list[ModInfo] = []
    by_id: dict[str, ModInfo] = {}

    for mod in scanned:
        if mod.reason:
            rejected.append(mod)
            continue
        if mod.loaders and loader not in mod.loaders:
            mod.reason = f"不是 {loader} 模組"
            rejected.append(mod)
            continue
        if mod.client_only:
            mod.reason = "client-only 模組，不適合放伺服器"
            rejected.append(mod)
            continue
        if mod.minecraft_rules and not any(rule_matches(rule, mc_version) for rule in mod.minecraft_rules):
            mod.reason = f"Minecraft 版本不符合: {', '.join(mod.minecraft_rules)}"
            rejected.append(mod)
            continue
        existing = by_id.get(mod.mod_id)
        if existing and compare_versions(existing.version, mod.version) >= 0:
            mod.reason = f"重複 mod id: {mod.mod_id}，保留 {existing.path.name}"
            rejected.append(mod)
            continue
        if existing:
            existing.reason = f"重複 mod id: {mod.mod_id}，保留 {mod.path.name}"
            rejected.append(existing)
        by_id[mod.mod_id] = mod

    accepted = list(by_id.values())
    accepted_ids = {mod.mod_id for mod in accepted}
    final = []
    for mod in accepted:
        hit = sorted(mod.conflicts & accepted_ids)
        if hit:
            mod.reason = f"metadata 宣告衝突: {', '.join(hit)}"
            rejected.append(mod)
        else:
            final.append(mod)
    return final, rejected


def get_minecraft_versions() -> list[str]:
    data = fetch_json(MOJANG_MANIFEST)
    versions = []
    for item in data["versions"]:
        version = item.get("id", "")
        if item.get("type") == "release" and re.match(r"^1\.\d+(\.\d+)?$", version):
            versions.append(version)
    return versions


def get_fabric_loaders(mc_version: str) -> list[str]:
    data = fetch_json(f"{FABRIC_META}/versions/loader/{mc_version}")
    return [item["loader"]["version"] for item in data]


def get_latest_fabric_installer() -> str:
    data = fetch_json(f"{FABRIC_META}/versions/installer")
    stable = [item["version"] for item in data if item.get("stable")]
    return stable[0] if stable else data[0]["version"]


def get_forge_versions(mc_version: str) -> list[str]:
    xml_text = http_get(f"{FORGE_MAVEN}/maven-metadata.xml").decode("utf-8")
    root = ET.fromstring(xml_text)
    versions = []
    prefix = f"{mc_version}-"
    for node in root.findall("./versioning/versions/version"):
        full = node.text or ""
        if full.startswith(prefix):
            versions.append(full[len(prefix):])
    return sorted(set(versions), key=simple_version_key, reverse=True)


def run_java(args: list[str], cwd: Path, log) -> None:
    log("執行: " + " ".join(args))
    process = subprocess.Popen(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    assert process.stdout is not None
    for line in process.stdout:
        line = line.strip()
        if line:
            log(line)
    code = process.wait()
    if code != 0:
        raise subprocess.CalledProcessError(code, args)


def write_forge_start_script(target: Path, mc_version: str, loader_version: str, java_memory: str) -> None:
    args_file = target / "libraries" / "net" / "minecraftforge" / "forge" / f"{mc_version}-{loader_version}" / "win_args.txt"
    bat = target / "start_server.bat"
    (target / "user_jvm_args.txt").write_text(f"-Xmx{java_memory}\n", encoding="utf-8")
    if args_file.exists():
        bat.write_text(f"@echo off\njava @user_jvm_args.txt @{args_file.as_posix()} nogui\npause\n", encoding="utf-8")
        return

    candidates = sorted(target.glob(f"forge-{mc_version}-{loader_version}*.jar"), key=lambda path: path.name)
    server_jars = [path for path in candidates if "installer" not in path.name and "sources" not in path.name]
    if server_jars:
        bat.write_text(f"@echo off\njava -Xmx{java_memory} -jar {server_jars[0].name} nogui\npause\n", encoding="utf-8")
    else:
        bat.write_text("@echo off\necho 找不到 Forge 啟動參數，請檢查 installer 輸出。\npause\n", encoding="utf-8")


def create_server_files(target: Path, loader: str, mc_version: str, loader_version: str, mod_dir: Path, java_memory: str, log) -> None:
    target.mkdir(parents=True, exist_ok=True)
    mods_target = target / "mods"
    mods_target.mkdir(exist_ok=True)
    (target / "eula.txt").write_text("eula=true\n", encoding="utf-8")

    accepted, rejected = filter_mods(mod_dir, loader, mc_version)
    for mod in accepted:
        shutil.copy2(mod.path, mods_target / mod.path.name)

    report = target / "mod_report.txt"
    lines = [f"Minecraft: {mc_version}", f"Loader: {loader} {loader_version}", "", "已安裝模組:"]
    lines.extend(f"- {mod.name} ({mod.mod_id}) {mod.version} :: {mod.path.name}" for mod in accepted)
    lines.extend(["", "已排除模組:"])
    lines.extend(f"- {mod.path.name}: {mod.reason}" for mod in rejected)
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")

    if loader == "fabric":
        installer_version = get_latest_fabric_installer()
        installer_jar = target / f"fabric-installer-{installer_version}.jar"
        url = f"{FABRIC_MAVEN}/{installer_version}/fabric-installer-{installer_version}.jar"
        download(url, installer_jar, log)
        run_java([
            "java", "-jar", str(installer_jar), "server",
            "-mcversion", mc_version,
            "-loader", loader_version,
            "-downloadMinecraft",
            "-dir", str(target),
        ], target, log)
        (target / "start_server.bat").write_text(f"@echo off\njava -Xmx{java_memory} -jar fabric-server-launch.jar nogui\npause\n", encoding="utf-8")
    else:
        forge_build = f"{mc_version}-{loader_version}"
        installer_jar = target / f"forge-{forge_build}-installer.jar"
        url = f"{FORGE_MAVEN}/{forge_build}/forge-{forge_build}-installer.jar"
        download(url, installer_jar, log)
        run_java(["java", "-jar", str(installer_jar), "--installServer"], target, log)
        write_forge_start_script(target, mc_version, loader_version, java_memory)

    log(f"完成：安裝 {len(accepted)} 個模組，排除 {len(rejected)} 個。報告在 {report}")


class InstallerApp:
    def __init__(self, root: Tk) -> None:
        self.root = root
        self.root.title(APP_NAME)
        self.root.geometry("980x680")
        self.events: queue.Queue[str] = queue.Queue()
        self.loader = StringVar(value="fabric")
        self.mc_version = StringVar()
        self.loader_version = StringVar()
        self.mod_dir = StringVar()
        self.target_dir = StringVar(value=str(Path.home() / "Desktop" / "minecraft_server"))
        self.memory = StringVar(value="4G")
        self.build_ui()
        self.root.after(100, self.drain_events)
        threading.Thread(target=self.load_minecraft_versions, daemon=True).start()

    def build_ui(self) -> None:
        outer = ttk.Frame(self.root, padding=16)
        outer.pack(fill=BOTH, expand=True)
        ttk.Label(outer, text=APP_NAME, font=("Segoe UI", 17, "bold")).pack(anchor="w")

        form = ttk.Frame(outer)
        form.pack(fill=X, pady=12)
        form.columnconfigure(1, weight=1)

        ttk.Label(form, text="Loader").grid(row=0, column=0, sticky="w", pady=5)
        loader_box = ttk.Frame(form)
        loader_box.grid(row=0, column=1, sticky="w", pady=5)
        ttk.Radiobutton(loader_box, text="Fabric", variable=self.loader, value="fabric", command=self.refresh_loader_versions).pack(side=LEFT)
        ttk.Radiobutton(loader_box, text="Forge", variable=self.loader, value="forge", command=self.refresh_loader_versions).pack(side=LEFT, padx=12)

        ttk.Label(form, text="Minecraft 版本").grid(row=1, column=0, sticky="w", pady=5)
        self.mc_combo = ttk.Combobox(form, textvariable=self.mc_version, state="readonly", width=28)
        self.mc_combo.grid(row=1, column=1, sticky="w", pady=5)
        self.mc_combo.bind("<<ComboboxSelected>>", lambda _event: self.refresh_loader_versions())

        ttk.Label(form, text="Loader 版本").grid(row=2, column=0, sticky="w", pady=5)
        self.loader_combo = ttk.Combobox(form, textvariable=self.loader_version, state="readonly", width=40)
        self.loader_combo.grid(row=2, column=1, sticky="w", pady=5)

        self.path_row(form, 3, "模組資料夾", self.mod_dir, self.choose_mod_dir)
        self.path_row(form, 4, "伺服器輸出資料夾", self.target_dir, self.choose_target_dir)

        ttk.Label(form, text="記憶體").grid(row=5, column=0, sticky="w", pady=5)
        ttk.Entry(form, textvariable=self.memory, width=14).grid(row=5, column=1, sticky="w", pady=5)

        buttons = ttk.Frame(outer)
        buttons.pack(fill=X, pady=8)
        ttk.Button(buttons, text="重新抓版本", command=lambda: threading.Thread(target=self.load_minecraft_versions, daemon=True).start()).pack(side=LEFT)
        ttk.Button(buttons, text="掃描模組", command=self.scan_only).pack(side=LEFT, padx=8)
        ttk.Button(buttons, text="開始安裝", command=self.install).pack(side=RIGHT)

        self.log_box = ttk.Treeview(outer, columns=("message",), show="headings", height=22)
        self.log_box.heading("message", text="Log")
        self.log_box.column("message", width=920, anchor="w")
        self.log_box.pack(fill=BOTH, expand=True, pady=(8, 0))

    def path_row(self, parent: ttk.Frame, row: int, label: str, variable: StringVar, command) -> None:
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=5)
        line = ttk.Frame(parent)
        line.grid(row=row, column=1, sticky="ew", pady=5)
        line.columnconfigure(0, weight=1)
        ttk.Entry(line, textvariable=variable).grid(row=0, column=0, sticky="ew")
        ttk.Button(line, text="選擇", command=command).grid(row=0, column=1, padx=(8, 0))

    def log(self, message: str) -> None:
        self.events.put(message)

    def drain_events(self) -> None:
        while True:
            try:
                message = self.events.get_nowait()
            except queue.Empty:
                break
            self.log_box.insert("", END, values=(message,))
            self.log_box.yview_moveto(1)
        self.root.after(100, self.drain_events)

    def choose_mod_dir(self) -> None:
        path = filedialog.askdirectory(title="選擇模組資料夾")
        if path:
            self.mod_dir.set(path)

    def choose_target_dir(self) -> None:
        path = filedialog.askdirectory(title="選擇伺服器輸出資料夾")
        if path:
            self.target_dir.set(path)

    def load_minecraft_versions(self) -> None:
        try:
            self.log("抓取 Minecraft 版本清單...")
            versions = get_minecraft_versions()
            self.root.after(0, lambda: self.set_mc_versions(versions))
        except Exception as exc:
            self.log(f"抓取 Minecraft 版本失敗: {exc}")

    def set_mc_versions(self, versions: list[str]) -> None:
        self.mc_combo["values"] = versions
        if versions and not self.mc_version.get():
            self.mc_version.set(versions[0])
        self.refresh_loader_versions()

    def refresh_loader_versions(self) -> None:
        if self.mc_version.get():
            threading.Thread(target=self.load_loader_versions, daemon=True).start()

    def load_loader_versions(self) -> None:
        loader = self.loader.get()
        mc_version = self.mc_version.get()
        try:
            self.log(f"抓取 {loader} {mc_version} 版本...")
            versions = get_fabric_loaders(mc_version) if loader == "fabric" else get_forge_versions(mc_version)
            self.root.after(0, lambda: self.set_loader_versions(versions))
        except Exception as exc:
            self.log(f"抓取 loader 版本失敗: {exc}")

    def set_loader_versions(self, versions: list[str]) -> None:
        self.loader_combo["values"] = versions
        self.loader_version.set(versions[0] if versions else "")

    def validate(self) -> bool:
        if not self.mc_version.get() or not self.loader_version.get():
            messagebox.showerror(APP_NAME, "請先選擇 Minecraft 和 loader 版本。")
            return False
        if not Path(self.mod_dir.get()).is_dir():
            messagebox.showerror(APP_NAME, "請選擇有效的模組資料夾。")
            return False
        if not self.memory.get().strip():
            messagebox.showerror(APP_NAME, "請輸入記憶體，例如 4G。")
            return False
        return True

    def scan_only(self) -> None:
        if not Path(self.mod_dir.get()).is_dir() or not self.mc_version.get():
            messagebox.showerror(APP_NAME, "請先選擇 Minecraft 版本和模組資料夾。")
            return
        accepted, rejected = filter_mods(Path(self.mod_dir.get()), self.loader.get(), self.mc_version.get())
        self.log(f"掃描完成：可安裝 {len(accepted)}，排除 {len(rejected)}")
        for mod in accepted:
            self.log(f"  OK {mod.name} ({mod.mod_id}) {mod.version}")
        for mod in rejected:
            self.log(f"  排除 {mod.path.name}: {mod.reason}")

    def install(self) -> None:
        if self.validate():
            threading.Thread(target=self.install_worker, daemon=True).start()

    def install_worker(self) -> None:
        try:
            create_server_files(
                target=Path(self.target_dir.get()),
                loader=self.loader.get(),
                mc_version=self.mc_version.get(),
                loader_version=self.loader_version.get(),
                mod_dir=Path(self.mod_dir.get()),
                java_memory=self.memory.get().strip(),
                log=self.log,
            )
        except urllib.error.URLError as exc:
            self.log(f"下載失敗: {exc}")
        except FileNotFoundError as exc:
            self.log(f"找不到必要程式，請確認已安裝 Java 並可執行 java: {exc}")
        except subprocess.CalledProcessError as exc:
            self.log(f"installer 執行失敗，exit code {exc.returncode}: {exc.cmd}")
        except Exception as exc:
            self.log(f"安裝失敗: {exc}")


def main() -> int:
    root = Tk()
    InstallerApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
