# NanoPerf

轻量、绿色的 Windows 桌面性能监控小组件 —— 单个 EXE，常驻系统托盘，三种样式、七项指标。

[![Platform](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011%20x64-0078D6?logo=windows&logoColor=white)](#下载)
[![Python](https://img.shields.io/badge/python-3.10%20--%203.12-3776AB?logo=python&logoColor=white)](#从源码运行)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)

<p align="center">
  <img src="docs/screenshots/center-dark.png" alt="置顶居中样式（深色，示例数据）" width="845">
</p>
<p align="center">
  <img src="docs/screenshots/card-light.png" alt="列表卡片样式（浅色，示例数据）" width="280">
</p>
<p align="center"><sub>界面预览（示例数据）：置顶居中 · 深色 / 列表卡片 · 浅色。实际显示的指标取决于系统和硬件支持。</sub></p>

## 下载

从 [Releases](https://github.com/KirisameRiENa/NanoPerf/releases/latest) 下载最新的 `NanoPerf-1.1.3-windows-x64.zip`，完整解压后双击 `NanoPerf.exe`。

- **系统要求**：Windows 10 / Windows 11（64 位）
- **无需安装**：不需要 Python、运行库或管理员权限
- **便携使用**：请解压到当前用户可写的普通目录，不要直接在压缩包内运行，也不建议放入 `Program Files`
- **配置位置**：首次运行会在 EXE 同级目录自动生成 `NanoPerf.json`

> 本项目没有购买商业代码签名。Windows 首次运行时可能显示“未知发布者”或 SmartScreen 提示；请确认文件来自本仓库的 Releases，并可在下载后核对 Release 说明中的 SHA-256。不需要关闭杀毒软件或 Windows 安全中心。

## 功能特性

- **三种显示样式**：顶部状态栏、置顶居中栏、可拖动的列表卡片；各样式分别保留自己的位置，顶部状态栏和置顶居中栏还会记住所在显示器。
- **七项监控指标**：CPU 占用、内存占用、实时网络上下行、CPU 温度、显卡温度、显卡占用、显存占用，全部可以单独开关。
- **固定槽位布局**：顶部状态栏和置顶居中栏为百分比、温度、网络速率预留固定宽度数值槽。数值变化只在槽位内显示，不会推动其他图标或数值，也不会改变窗口宽度；窗口只在指标可见集合、进度条、屏幕/缩放或样式等结构变化时重新计算尺寸。
- **置顶居中栏**：位于屏幕顶部中央，默认宽度为屏幕宽度的 33%，可在菜单中实时调节（最窄为当前布局所需宽度，最宽 100%）；窗口置顶可以自由开关；顶部两角为直角，底部两角保持圆角。
- **主题与外观**：浅色、深色、跟随系统；背景透明度可调；支持鼠标点击穿透（开启后请从托盘右键菜单修改设置）。
- **系统托盘常驻**：托盘图标本身显示 CPU 占用圆环；左键单击显示或隐藏组件，右键打开完整设置菜单。
- **绿色便携**：单个 EXE，配置保存为本地 JSON；不写日志、不联网、不上传数据。
- **开机自启**：可选写入当前用户的 Windows 启动项。

完整操作说明、配置字段和常见问题见 [`NanoPerf 使用说明书.md`](NanoPerf%20使用说明书.md)。

## 实测资源占用

测试环境：AMD Ryzen 5 5600、Radeon RX 7700 XT、32 GB 内存、Windows 11 64 位、2560×1440 @ 125%。1.1.3 版单文件 EXE 在空载、默认配置下采样约 30 秒：

| 项目 | 实测值 |
|---|---|
| 稳定空闲 CPU（按任务管理器口径折算为全机百分比） | 平均约 **0.07%** |
| 100 毫秒窗口 CPU 峰值（全机百分比） | 约 **1.21%** |
| EXE 主进程专用工作集 | 约 **27.5–29.1 MB** |
| EXE 主进程提交内存 | 约 **30.9–33.2 MB** |

受 Python 与 PyQt6 运行时影响，内存占用高于原生 C++ 实现，在不同 Windows 版本、显卡驱动和系统负载下也会有所不同。完整测量方法、设计目标与说明见说明书第 7 章。

## 数据来源

| 指标 | 主要来源 |
|---|---|
| CPU 占用、内存占用、网络速率 | psutil（Windows 原生性能接口） |
| CPU 温度 | WMI ACPI 热区；不可用时尝试 Windows 热区性能计数器 |
| 显卡温度 | WMI；NVIDIA 驱动可用时回退 NVML，AMD 驱动可用时回退 ADL（`atiadlxx.dll`） |
| 显卡占用、显存占用 | Windows PDH 的 GPU Engine / GPU Adapter Memory 计数器，必要时回退 NVML |
| 显存总量 | 显示适配器注册表信息 |

所有硬件采集都在低优先级后台线程中执行；读取失败的指标会自动隐藏，不影响其他功能。

## 已知限制

- **CPU 温度可能不显示**：温度依赖系统通过标准 ACPI/WMI 热区或 Windows 热区性能计数器提供数据。部分 AMD 桌面平台（包括开发测试用的 Ryzen 5 5600）不通过这些标准接口暴露 CPU 温度；当前版本不会为了读取温度而请求管理员权限或加载内核驱动，因此该指标会自动隐藏。
- **显卡温度依赖驱动**：需要驱动正常并提供 WMI、NVML（NVIDIA）或 ADL（AMD）接口；部分虚拟机、远程桌面或精简系统可能没有 GPU 性能计数器。
- **没有代码签名**：Windows SmartScreen 可能提示未知发布者。请只从本仓库 Releases 下载；如校验和不一致，请不要运行。
- **仅支持 Windows 10/11 64 位**；网络速率是系统接口汇总值，可能与单个网卡或任务管理器的显示略有差异。

## 从源码运行

需要 Windows 10/11 64 位和 Python 3.10–3.12（已在 Python 3.12.14 上验证）。建议使用虚拟环境：

```powershell
python -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements.txt
python NanoPerf.py
```

源码运行时，配置会生成在 `NanoPerf.py` 同级目录。用 `pythonw NanoPerf.py` 启动可隐藏控制台窗口。

## 打包为 EXE

安装依赖后，在项目根目录执行：

```powershell
pyinstaller --noconfirm --clean --onefile --windowed --name NanoPerf --icon NanoPerf.ico --optimize 2 --exclude-module tkinter --exclude-module unittest --exclude-module pydoc --exclude-module doctest --exclude-module pip --exclude-module setuptools --exclude-module wheel --exclude-module PyQt6.QtNetwork --exclude-module PyQt6.QtQml --exclude-module PyQt6.QtQuick --exclude-module PyQt6.QtOpenGL --exclude-module PyQt6.QtDBus --exclude-module PyQt6.QtTest --exclude-module PyQt6.QtSql --exclude-module PyQt6.QtXml --exclude-module PyQt6.QtSvg NanoPerf.py
```

产物位于 `dist\NanoPerf.exe`。说明书的“源码运行与打包”章节还给出了参数说明和受限环境中的完整性标签排查方法。

### 项目结构

```text
NanoPerf/
├─ NanoPerf.py              主程序（单文件）
├─ NanoPerf.ico             EXE 图标
├─ NanoPerf 使用说明书.md    完整使用说明书
├─ requirements.txt         运行与打包依赖
├─ README.md
├─ LICENSE
└─ docs/screenshots/        README 界面预览
```

## 问题反馈

欢迎在 [Issues](https://github.com/KirisameRiENa/NanoPerf/issues) 提交问题。反馈时请写明 Windows 版本、CPU 与显卡型号、NanoPerf 版本以及具体现象；涉及界面布局时请附上截图。请勿上传个人配置文件或与问题无关的本机信息。

## 许可证

本项目采用 [MIT License](LICENSE)。
