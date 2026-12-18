"""Windows double-click launcher. Called with the project's isolated interpreter."""
from importlib import metadata
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from urllib.request import ProxyHandler, build_opener


ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = ROOT / "requirements" / "requirements_workbench.txt"


def installed():
    """Check the pinned workbench packages locally, including on offline restarts."""
    for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        pin = line.partition("#")[0].strip()
        if not pin:
            continue
        name, version = pin.split("==")
        try:
            if metadata.version(name) != version:
                return False
        except metadata.PackageNotFoundError:
            return False
    return True


def ensure_dependencies():
    if installed():
        print("[2/3] 工作台依赖已就绪，跳过下载。")
        return
    print("[2/3] 正在安装或更新工作台依赖，首次安装需要联网…")
    pip = [sys.executable, "-I", "-m", "pip", "--disable-pip-version-check"]
    subprocess.run([*pip, "install", "-r", str(REQUIREMENTS)], check=True)
    subprocess.run([*pip, "check"], check=True)


def choose_port():
    # Port zero asks Windows to assign a free port when 8000 is occupied.
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", 8000))
        except OSError:
            print("8000 端口不可用，将自动分配其他本机端口。")
            return 0
    return 8000


def choose_mqtt_port():
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", 1883))
        except OSError:
            probe.bind(("127.0.0.1", 0))
            print("1883 端口不可用，MQTT 将使用其他本机端口。")
        return probe.getsockname()[1]


def open_workbench(url):
    if os.environ.get("WARD_NO_BROWSER") != "1":
        try:
            os.startfile(url)
        except OSError:
            print("无法打开默认浏览器，请手动访问", url)


def reopen_workbench(url):
    try:
        with build_opener(ProxyHandler({})).open(url + "/api/capabilities", timeout=3) as response:
            capabilities = json.load(response)
    except (OSError, ValueError) as exc:
        raise SystemExit("现有工作台暂未响应，请检查原启动窗口。") from exc
    if not capabilities.get("mqtt"):
        raise SystemExit("现有工作台正在使用本地采样。请结束巡检，在原窗口按 Ctrl+C，然后重新双击本脚本启用 MQTT。")
    if capabilities.get("mqtt_connected") is False:
        raise SystemExit("现有工作台的 MQTT 尚未连接，请查看原启动窗口。")
    print(f"已启动 MQTT 工作台，网页地址 {url}")
    open_workbench(url)


def launch():
    import msvcrt

    os.chdir(ROOT)
    env = ROOT / "venv"
    if sys.prefix == sys.base_prefix or not env.samefile(sys.prefix):
        raise RuntimeError("请从项目根目录双击「一键启动.bat」，以免更改其他 Python 环境。")

    # Lock byte zero for the lifetime of the server. A second click can read
    # the port after that byte, but cannot start another writer on outputs/.
    with (env / "workbench.lock").open("a+b", buffering=0) as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            lock.seek(1)
            port = lock.read()
            if port.isdigit() and 0 < int(port) < 65536:
                reopen_workbench(f"http://127.0.0.1:{int(port)}")
            else:
                print("工作台正在启动，请查看原窗口。")
            return
        lock.truncate(0)
        lock.write(b" ")
        ensure_dependencies()
        sys.path.insert(0, str(ROOT))
        from ward_patrol_web import server

        mqtt_port = choose_mqtt_port()

        def ready(url):
            lock.write(url.rsplit(":", 1)[1].encode("ascii"))
            print(f"MQTT 已连接，代理端口 {mqtt_port}。网页地址 {url}")
            print("请保持此窗口开启。按 Ctrl+C 停止工作台。")
            open_workbench(url)

        print("[3/3] 正在启动病区巡查工作台（MQTT 模拟采样）…")
        server.main(["--port", str(choose_port()), "--mqtt-port", str(mqtt_port)], on_ready=ready)


if __name__ == "__main__":
    try:
        launch()
    except subprocess.CalledProcessError:
        sys.exit("依赖安装或检查失败，请检查上方 pip 提示和网络连接，再重新双击。")
    except KeyboardInterrupt:
        sys.exit(0)
