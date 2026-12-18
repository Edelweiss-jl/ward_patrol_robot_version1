# 病区巡查机器人工作台

在浏览器中搭建多楼层病区，配置机器人车队，登记模拟患者，再下发床旁巡检任务。运行时可以观察车辆派发、避障、乘梯和充电，结束后可以查看每张床的模拟体征、异常处理记录和整段巡查回放。

**第一次运行建议先用内置地图、单台车和一张床。** 基础演示只需要 Python 和浏览器，无需 GPU、Node.js、云端密钥或外部 MQTT 服务。项目用于教学和仿真，请使用虚构资料。

[快速启动](#快速启动) · [第一次巡查](#第一次巡查) · [功能与入口](#功能与入口) · [启动选项](#启动选项) · [可选依赖](#可选依赖) · [常见问题](#常见问题) · [测试与开发](#测试与开发)

## 快速启动

### Windows 一键安装和启动

1. 电脑上需要有 **64 位 Python 3.10 或更高版本**，推荐 [Python 3.10 x64](https://www.python.org/downloads/windows/)。安装时勾选「Add Python to PATH」。已有可用 Python 的同学可以跳过这一步。
2. 克隆完整仓库，或在 GitHub 选择「Code → Download ZIP」后解压。进入包含本 README 的文件夹，双击 **[一键启动.bat](一键启动.bat)**。请保留脚本和其他项目文件的相对位置。
3. 首次启动请保持联网。脚本会在项目内创建或复用 `venv`，安装[工作台依赖](requirements/requirements_workbench.txt)，启动服务并打开默认浏览器。看到工作台后，按[第一次巡查](#第一次巡查)完成一次床旁巡检。

**日常使用**时直接双击同一个文件。依赖版本符合要求时会跳过安装。请保持启动窗口开启，按 `Ctrl+C` 停止服务。关闭浏览器后再次双击，可以重新打开本次运行。更新代码后先停止旧服务，再双击启动。

脚本使用 `zhongyi` 引擎和 `--no-mqtt` 本地采样，数据保存在 `outputs/`。默认打开 [http://127.0.0.1:8000/](http://127.0.0.1:8000/)。若端口已被占用，脚本会自动选择空闲端口，请以窗口打印的地址为准。若已有手动启动的服务在使用同一份数据，请先关闭它。

一键安装支持地图编辑、三维预览、车队调度、床旁采样和历史回放。需要 `editable` 引擎或 PyBullet 图形窗口时，另按下方完整安装步骤补装物理仿真依赖。底图识别、IFC 和训练环境见[可选依赖](#可选依赖)。

### 准备环境

| 项目 | 建议配置 |
| --- | --- |
| 开发环境 | Windows 64 位、PowerShell、Git。以下命令以 Windows 为例 |
| Python | 推荐 **CPython 3.10 x64**。用 `py -3.10 -V` 确认版本，避免误用其他 Python 环境 |
| 浏览器 | Chrome 或 Edge，三维视图需要 WebGL |
| 本地端口 | Web 默认使用 `127.0.0.1:8000`。下面的首次启动命令不占用 MQTT 端口 |

### 手动安装完整 Web 环境

在准备存放项目的目录打开 PowerShell，依次运行以下命令。如果已经克隆过，直接进入仓库根目录。若已通过一键脚本创建 `venv`，可直接从升级 pip 的命令开始。

```powershell
git clone https://github.com/Edelweiss-jl/ward_patrol_robot_version1.git
cd ward_patrol_robot_version1
py -3.10 -m venv venv
.\venv\Scripts\python.exe -m pip install --upgrade pip
.\venv\Scripts\python.exe -m pip install -r requirements/requirements_web.txt numpy==1.26.4
.\venv\Scripts\python.exe -m pip check
```

[Web 依赖清单](requirements/requirements_web.txt)包含 PyBullet、Paho MQTT 和 aMQTT。额外固定 NumPy 1.26.4，方便后续共用图像处理和训练环境。`pip check` 应显示 `No broken requirements found.`。如果安装停在 `Building wheel for pybullet`，见[常见问题](#常见问题)。

所有命令都在包含 `ward_patrol_web/` 和 `requirements/` 的**仓库根目录**运行。直接指定虚拟环境的 Python 即可，无需激活环境或修改 PowerShell 执行策略。

### 启动工作台

```powershell
.\venv\Scripts\python.exe -X utf8 -m ward_patrol_web.server --no-mqtt
```

终端显示 `http://127.0.0.1:8000` 后，保持窗口开启，在浏览器打开 **[巡查工作台](http://127.0.0.1:8000/)**。首次启动会初始化地图模板。`--no-mqtt` 在进程内模拟体征采样，适合先验证地图、调度和回放。

在终端按 `Ctrl+C` 停止服务。下次进入仓库根目录，重复上面这一条启动命令即可。要查看当前模式，可在另一个 PowerShell 窗口运行以下命令，预期看到 `engine` 为 `zhongyi`、`mqtt` 为 `False`。

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/capabilities
```

<details>
<summary>使用已有 Python 3.10、Conda、Linux 或 macOS</summary>

如果电脑没有 `py` 启动器，但 `python -V` 显示 3.10.x，用 `python -m venv venv` 创建环境。已经使用独立 Conda 环境的同学可以直接在该环境中运行 `python -m pip` 和 `python -m ward_patrol_web.server`。

Linux 或 macOS 可在克隆后进入仓库根目录，使用以下等价命令。后续示例中的 `.\venv\Scripts\python.exe` 相应替换为 `./venv/bin/python`。不同平台可能需要本地编译 PyBullet。

```bash
python3.10 -m venv venv
./venv/bin/python -m pip install --upgrade pip
./venv/bin/python -m pip install -r requirements/requirements_web.txt numpy==1.26.4
./venv/bin/python -m pip check
./venv/bin/python -X utf8 -m ward_patrol_web.server --no-mqtt
```

</details>

## 第一次巡查

以下流程使用默认的 `zhongyi` 引擎。第一次建议选择同层的车辆和床位，先确认一台车可以完成一次巡检。

| 步骤 | 操作 | 检查结果 |
| --- | --- | --- |
| 1. 保存地图 | 在「配置 → 病区地图」选择内置模板，点「从此模板建图」，再点「保存新版本」 | 「已保存地图」里出现独立的地图版本，原模板仍可复用 |
| 2. 准备车队 | 进入「配置 → 机器人车队」，为一台启用的车辆选择车型、楼层和普通停车点。点「保存车队配置」，做「车型通行预览」，再点「准备当前地图」 | 车辆有独立车位，目标床旁服务点可达，准备完成 |
| 3. 登记床位 | 在「巡检 → 巡检任务」打开[床位管理](http://127.0.0.1:8000/beds)，选择刚保存的地图和对应楼层。选空床，填写虚构姓名和年龄，点「登记待入住」，再「确认入住」 | 床位显示已入住。记下楼层和床号 |
| 4. 保存任务 | 回到「巡检任务」，点「创建任务」，选择刚登记的床位，保留自动派车，点「保存任务」 | 展开「任务队列」可以看到任务编号。此时车辆仍在等待启动 |
| 5. 启动巡查 | 进入「巡检 → 实时执行」，点「启动巡查」 | 队列自动下发。观察车辆接单、抵达床旁、停留和完成任务 |
| 6. 查看结果 | 回到床位管理查看「巡检体征记录」，或在「历史回放」选择本次运行 | 可以核对本次采样和路线。已有快照的运行支持拖动时间轴 |

**床位状态会影响采样。** 空床不能新建床旁巡查任务，待入住床位可以排队。下发时已确认入住，且完成时仍为同一次入住，才会记录模拟体征。出院再入住会分开保存记录。

想先看算法效果，可以在「机器人车队 → 通行检查与巡查准备」打开 A\* 单步演示，或直接打开 [D* Lite 动态避障演示](http://127.0.0.1:8000/planner)。两个演示都不会给实际仿真车队派发任务。

## 功能与入口

| 功能 | 可以做什么 |
| --- | --- |
| [病区地图](http://127.0.0.1:8000/#map) | 从模板或空白病区建图，编辑楼层、墙、门、家具、床位、服务点、停车点和充电桩。支持跨层井道、电梯门向与停靠层配置，地图可保存多个版本、导入或导出 JSON |
| [三维预览](http://127.0.0.1:8000/model3d) | 浏览病区布局。工作台支持「人眼漫游」和切换楼层，在「实时执行 → 机器人视角」选择车辆可查看第一人称画面 |
| [机器人车队](http://127.0.0.1:8000/#fleet) | 管理车型和车辆，检查通道净宽、服务点可达性与停车位分配，设置返停充电阈值 |
| [床位管理](http://127.0.0.1:8000/beds) | 登记、确认入住、修改资料、办理出院，按入住记录查看床旁模拟采样 |
| [巡检任务](http://127.0.0.1:8000/#tasks) | 按床位、病房或楼层创建任务，指定车辆或自动派车，查看队列、重新执行普通任务，跟踪异常和复检 |
| [实时执行](http://127.0.0.1:8000/#monitor) | 观察车辆轨迹、床旁停留、电梯占用、测距、改道、充电和任务进度。可暂停、继续、调整车速和仿真倍速 |
| [历史回放](http://127.0.0.1:8000/#replay) | 按地图版本和时间查看历史快照，拖动时间轴，导出事件。在「记录 → 归档管理」管理地图、任务和异常归档 |
| [简易监控](http://127.0.0.1:8000/monitor) | 保留轻量监控入口。`/editor` 与首页进入同一个完整工作台 |

### 调度、避障与充电

- **路径规划**采用 A\* 首次寻路。默认引擎在剩余路线无需乘梯且需要绕行时尝试 D\* Lite，可复用上次的搜索结果。需要乘梯或增量搜索失败时回到 A\*。在「实时执行 → 车辆状态」查看改道次数与算法。
- **多车策略**默认使用常规调度。准备巡查后，在「实时执行 → 运行设置与诊断 → 调度与避障策略」选择 Maskable PPO 派车、PPO 雷达避障、MAPPO 车队协同或联合策略，再点「应用策略」。工作台读取仓库内的 [JSON 策略](ward_patrol/zhongyi/trained/)，无需先训练。该面板还可查看训练曲线和策略对比。
- **实时监控**中的橙点表示固定物体回波，红点表示车辆或动态障碍回波。乘梯时暂停展示该车射线。「车速」调整水平行驶速度（0.25–2 米/仿真秒），「倍速」改变整体仿真时钟。
- **固定车位**默认在电量不高于 50% 时充至 100%。每台车要绑定独立的普通停车点。修改车辆阈值后保存车队并重新准备巡查。
- **共享充电桩**可在地图中拖入，也可将未分配的车位改为共享桩。桩位和对接区应避开电梯口、候梯区和窄通道。车辆续航不足时优先预约同层可达空桩，跨层时先预约再乘梯，通常补至 80%。默认每仿真分钟增加 20 个百分点，暂停或结束后停止变化。预约、等待、充电和释放可在车辆状态与事件记录中查看。

## 启动选项

先按 `Ctrl+C` 停止旧服务，再按场景选择**一条**命令。

```powershell
# 默认模式。使用 zhongyi 引擎，自动启动本机 MQTT 代理与客户端
.\venv\Scripts\python.exe -X utf8 -m ward_patrol_web.server

# 离线演示。改用 8080 端口，数据单独保存在 outputs/demo
.\venv\Scripts\python.exe -X utf8 -m ward_patrol_web.server --no-mqtt --port 8080 --workspace outputs/demo

# 原仿真引擎。使用进程内采样，便于测试人工确认和动态障碍
.\venv\Scripts\python.exe -X utf8 -m ward_patrol_web.server --engine editable --no-mqtt

# 在原仿真引擎中同时打开 PyBullet 图形窗口
.\venv\Scripts\python.exe -X utf8 -m ward_patrol_web.server --engine editable --gui --no-mqtt
```

- `--engine zhongyi` 是默认的中医引擎，支持三维巡检、多车策略和床旁停留采样。已完成且未归档的普通任务可「重新执行」，生成独立的新任务。异常复检从异常处理入口下发。
- `--engine editable` 支持人工确认、管理封路、行人交涉、推车搬移和[高级调度参数](docs/fast-dispatch.md)。任务重新执行时沿用编号，进度按最新轮次计算。`--gui` 仅适用于此引擎。
- `--port` 只改变 HTTP 端口。改成 8080 后打开 [http://127.0.0.1:8080/](http://127.0.0.1:8080/)，本文其他本地链接也要替换端口。
- `--workspace` 指定数据目录，默认是 `outputs/`。使用新的空目录可以从内置模板重新开始，原目录的数据仍会保留。

<details>
<summary>MQTT 通信与独立联调</summary>

默认引擎不带 `--no-mqtt` 时，会在 `127.0.0.1:1883` 启动内置代理和三个客户端，无需另开服务。点击右上角「MQTT 已连接」可检查设备心跳、待回执数和最近 20 条消息。车辆每两秒发送一次心跳，超过六秒未收到则标记离线。任务与采样请求使用 QoS 1。

| 主题 | 用途 |
| --- | --- |
| `robot/{id}/task`、`robot/auto/task` | 指定车辆或自动派车 |
| `robot/{id}/pose`、`robot/{id}/battery`、`robot/{id}/lidar`、`robot/{id}/heartbeat` | 位姿、电量、测距和心跳 |
| `elevator/{id}/status` | 电梯楼层与占用状态 |
| `ward/patrol/bed/arrival`、`ward/patrol/bed/status` | 床旁采样请求和回执 |
| `bed/{id}/vitals`、`ward/alerts` | 已确认的体征及异常通知 |

要验证 `editable` 引擎的独立采样链路，请先停止占用 1883 端口的服务。在仓库根目录打开三个终端，分别运行下面三行，等前一个服务就绪再启动下一个。最后一行要显式指定 `editable`，以免默认引擎再次启动内置代理。

```powershell
.\venv\Scripts\python.exe -X utf8 -m ward_patrol.runtime.broker
.\venv\Scripts\python.exe -X utf8 -m ward_patrol.runtime.mqtt
.\venv\Scripts\python.exe -X utf8 -m ward_patrol_web.server --engine editable
```

</details>

## 可选依赖

先完成[快速启动](#快速启动)中的基础安装。按用途选择以下命令，装完后重启工作台。各模块共用同一个 Python 3.10 环境。

### 平面图建模与 IFC 导出

```powershell
# 本地几何识别（Pillow、OpenCV）和 IFC4 导出（IfcOpenShell）
.\venv\Scripts\python.exe -X utf8 -m pip install -r requirements/requirements_plan_extract.txt -r requirements/requirements_bim.txt numpy==1.26.4
```

在「病区地图 → 楼层 → 底图建模与 IFC 导出」选择 PNG 或 JPEG 底图。用图上两点的实际距离标定比例，取消勾选「深度学习识别」和「云端视觉模型」，再点「开始建模」。确认替换前先保存原地图，生成草案后核对墙线、门洞、家具和床位。保存新版本即可预览三维场景，点「导出 IFC」生成 IFC 文件。

### YOLO 家具识别与云端视觉模型

```powershell
# CPU 版 PyTorch、torchvision、Ultralytics 和平面图依赖
.\venv\Scripts\python.exe -X utf8 -m pip install -r requirements/requirements_detect.txt
.\venv\Scripts\python.exe -m pip check
```

本地 YOLO 使用仓库自带的 [baseline.pt](artifacts/detect/weights/baseline.pt)。安装时需要能访问 PyTorch 的 CPU 软件源。勾选「深度学习识别」后重新建模，查看状态提示确认实际使用的识别方式。只做 YOLO 识别无需云端密钥。

如果要改用云端识别，先安装平面图依赖。在项目根目录将 [.env.example](.env.example) 复制为 `.env`，已存在时直接编辑。填写 `VLM_API_KEY`，按服务商配置 `VLM_BASE_URL` 和 `VLM_MODEL`，重启后勾选「云端视觉模型」。启用时会将图像发送给所配置的服务商，请仅使用可分享的演示图，勿提交密钥或真实资料。

### 训练与评估

工作台里切换已有策略无需执行以下命令。要重新训练多车策略，可将实验结果写入独立目录，保留仓库自带模型。

```powershell
.\venv\Scripts\python.exe -X utf8 -m pip install -r requirements/requirements_training.txt numpy==1.26.4
.\venv\Scripts\python.exe -X utf8 -m tools.train_deep --seed 42 --updates 32 --batch 4 --eval 10 --output outputs/experiment
```

训练、续训和评估参数见[深度强化学习训练与验证](docs/深度强化学习训练与验证.md)。单车与双车 PPO 实验使用独立的 [PPO 依赖清单](requirements/requirements_ppo.txt)，可参考[单车 PPO](docs/guides/README_ppo.md)、[双车 PPO](docs/guides/README_dual_ppo.md) 和[自适应规划](docs/guides/README_adaptive_patrol.md)。

## 数据与协作

- 默认数据目录为 `outputs/`。地图版本在 `maps/`，车队与任务分别保存在 `editor_config.json`、`editor_tasks.json`，床位登记保存在 `bed_census.json`，运行快照和事件位于 `runs/`。
- 地图编号、楼层和物理床位标识相同的版本共享床位登记。仅导入地图 JSON 不会一同导入入住资料、任务或历史运行。
- Git 忽略虚拟环境、`.env` 和运行数据。队友新克隆后会看到内置模板。共享自建地图时，使用「导出地图」把 JSON 交给队友，再在「病区地图」中导入并保存。需要保留全部记录时，先停止服务，再备份整个 `outputs/` 或 `--workspace` 指定的目录。
- 更新代码前先保存自己的修改并停止服务。在仓库根目录运行 `git pull --ff-only`，再双击「一键启动.bat」。如果可选依赖有变化，另执行对应的安装命令。

## 常见问题

| 现象 | 处理方法 |
| --- | --- |
| 双击后提示虚拟环境不可用 | 先关闭服务，确认已安装 64 位 Python 3.10 或更高版本。把项目里的 `venv` 改名为 `venv_backup`，重新双击即可创建新环境。保留 `outputs` 中的地图和巡查记录 |
| 首次安装中断或报网络错误 | 查看窗口中的 pip 错误，检查网络和软件源后再双击。若浏览器未自动打开，可复制终端输出的完整地址访问 |
| `py -3.10` 找不到解释器 | 运行 `py -0p` 查看已安装版本，或使用 Python 3.10 解释器的完整路径执行 `-m venv venv` |
| `Building wheel for pybullet` 耗时较长，或提示缺少 Microsoft Visual C++ | 没有匹配的预编译包时，pip 会从源码编译。Windows 下若提示缺少编译器，安装 Visual Studio Build Tools 的「使用 C++ 的桌面开发」组件和 Windows SDK，重新打开终端再执行安装 |
| `No module named ward_patrol_web` 或找不到依赖 | 确认当前目录能看到 `ward_patrol_web/`，安装与启动均使用 `.\venv\Scripts\python.exe`。使用 `-m ward_patrol_web.server`，模块名末尾不要加 `.py` |
| 网页打不开或端口被占用 | 保持服务终端运行。8000 被占用时加 `--port 8080` 并用新地址访问。1883 被占用时加 `--no-mqtt`，仅改 Web 端口无法解决 MQTT 冲突 |
| 「准备当前地图」失败 | 保存地图版本和车队，检查启用车辆的车型、楼层和停车点。共享充电桩不能作为固定车位。通行预览失败时检查门宽、障碍和电梯停靠层 |
| 任务已保存，车辆没有出发 | 核对当前地图版本、队列和准备状态，进入「实时执行」点「启动巡查」。如果已暂停则点「继续」 |
| 任务完成但没有体征 | 确认下发前已办理入住，巡查期间未出院或更换入住记录。使用 MQTT 时再检查连接和采样回执 |
| 三维视图空白或缺少建模模块 | 先检查浏览器 WebGL 和硬件加速。若提示缺少 `cv2`、`PIL` 或 `ifcopenshell`，安装对应的[可选依赖](#可选依赖)后重启 |

## 测试与开发

基础环境可先执行下面的快速回归，覆盖工作台、地图版本、跨层采样、任务重跑和增量重规划。部分前端检查调用 `node`，未安装 Node.js 时会跳过相应检查。

```powershell
.\venv\Scripts\python.exe -X utf8 -m unittest tests.test_workbench tests.test_team_integration -v
```

完整回归还涵盖平面图、IFC 和 PPO。先安装以下测试依赖，并确保系统可调用 `node`。运行联调脚本前，请先停止正在使用 1883 和 8011 端口的服务。

```powershell
.\venv\Scripts\python.exe -X utf8 -m pip install -r requirements/requirements_plan_extract.txt -r requirements/requirements_bim.txt -r requirements/requirements_ppo.txt
.\venv\Scripts\python.exe -m pip check
.\venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -t . -v
.\venv\Scripts\python.exe -X utf8 -m tools.verify_stage1
```

联调脚本会自行启动临时代理、采样服务和 Web 服务，结果写入 `outputs/stage1_acceptance/`。

| 目录 | 内容 |
| --- | --- |
| [ward_patrol_web/](ward_patrol_web/) | HTTP 服务、实时状态推送、工作台前端、床位管理、任务与回放 |
| [ward_patrol/](ward_patrol/) | 地图、仿真引擎、调度、避障、充电、底图识别及强化学习 |
| [ward_patrol_vitals_mqtt/](ward_patrol_vitals_mqtt/) | 独立模拟体征服务 |
| [requirements/](requirements/) · [artifacts/](artifacts/) | 分模块依赖、识别权重、实验模型与评估结果 |
| [tests/](tests/) · [tools/](tools/) | 回归测试、验收脚本、训练与评估工具 |
| [docs/](docs/) | 操作指南、算法说明与测试报告 |

进一步阅读可从[技术与算法导读](docs/技术与算法导读.md)开始，再按需查看[电梯与井道](docs/elevator-modeling.md)、[D* Lite 增量重规划](docs/dstar-lite.md)、[多车拥堵与行人避障](docs/多车拥堵与行人避障扩训.md)、[联合调度独立测试](docs/联合调度独立测试.md)及[逐场对照数据](docs/联合策略逐场对照.csv)。
