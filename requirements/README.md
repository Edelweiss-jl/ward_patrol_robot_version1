# Web 依赖

在项目根目录创建虚拟环境，然后安装 Web 工作台、机器人仿真和本地 MQTT 所需依赖。

```powershell
py -3.10 -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements/requirements_web.txt
```

## 平面图与三维建模

在同一个 Python 3.10 环境安装图像处理与 IFC 导出依赖。

```powershell
.\venv\Scripts\python.exe -X utf8 -m pip install -r requirements/requirements_plan_extract.txt -r requirements/requirements_bim.txt numpy==1.26.4
```

本地几何识别可以直接使用。云端识别需按根目录的 `.env.example` 配置。目标检测的可选依赖见 `requirements_detect.txt`。原有 PPO 训练环境使用 `requirements_ppo.txt` 的版本。
