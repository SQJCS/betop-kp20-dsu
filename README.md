# Switch 手柄 → DSU 体感桥（北通鲲鹏20 验证）

> [!WARNING]
> **本项目代码全部由 AI 编写**，只做过基本功能测试，**没有经过完整的代码审计或安全审计**。
> 如果你不接受 AI 生成的代码，请忽略此项目。

把 **Switch 模式手柄**自带的陀螺仪/加速度计，通过 **DSU（Cemuhook）协议**提供给游戏和模拟器。

已在 **北通鲲鹏20（绝尘白）** + [SavageWind Recomp 0.7.0-beta.1](https://github.com/Revivedx/SavageWindRecomp) 上完整验证，同时适用于其他会发 Switch `0x30` 报文的手柄，以及其他支持 DSU 的客户端。



### 北通鲲鹏20：怎样开启体感

默认情况下连接电脑时，它只是普通手柄（XInput / DInput），**没有体感数据**。要让它上报 IMU，必须进入 **Pro 模式**（兼容 Switch Pro、会上报 `0x30` 体感报文）：

**2.4G 接收器**

1. 手柄**先关机**；
2. 同时按住 **LB + B + Home** 开机；
3. 等待与接收器连接；
4. 呼吸灯闪烁几次后变成**黄色**，表示模式已开启；
5. `python betop_dsu.py --list` 能看到 `★ Switch 体感可用`。

**USB 有线**

1. 拔掉 USB 线；
2. 按住 **LB + B + Home** 不放；
3. 保持按住插入 USB 线，约 3 秒后松开；
4. 枚举为 `057E:2009`、产品串 `BTP-KP20D NS WIRED`，报文为 `0x30`、64 字节、约 50 Hz。

> 直接插线不按组合键，会进入有线 **XInput** 模式（`20BC:5158`）：
> 体感被固件换算成右摇杆，桥读不到原始 IMU。

> 蓝牙 NS 档在 PC 上实测只枚举成通用 HID 摇杆（64/64 字节），没有 `0x30` 报文，
> 也没有 `0x21` 应答，**无法使用体感**；请走 2.4G 接收器或有线 Pro 模式。

### 连接后为什么体感不能用

- **模式不对**：没进 Pro 模式时根本没有 IMU 报文，只有按键和摇杆；
- **蓝牙NS 档不可用**：如上，固件不出 Switch 厂商报文；
- **SDL 读不了这只克隆手柄**：它伪装成 `057E:2009`，但每帧 3 组 IMU 是**同一份复制 3 份**；SDL 的 Switch 驱动按「3 个样本均匀分布在 1/180 秒」推算时间戳，遇到重复采样会时间轴错乱，游戏里表现为 `motion timeout` / 时钟漂移，体感时有时无；
- **IMU 轴向是反的**：与标准 Switch 手柄不同，即使读到数据，方向也是错的。

本桥因此绕开 SDL：直接读 HID 的 `0x30`、按帧时间打时间戳、按标定重排轴向并修正量程，
再以标准 DSU 协议发给游戏。

> **名称说明**：手柄自带的「NS 档」（蓝牙）在 PC 上不可用；本项目所说的 **Pro 模式**，
> 指 2.4G 接收器或有线、按 **LB + B + Home** 进入、会上报 `0x30` 报文的模式。

## 支持范围

| 维度 | 支持情况 |
|---|---|
| 手柄 | 任何走 Switch 模式、发 `0x30` 报文的手柄：北通鲲鹏20、真实 Switch Pro、8BitDo 的 Switch 模式等；USB 与蓝牙连接都可以（输入报文长度自适应，蓝牙常见 362 字节） |
| 识别方式 | 自动枚举所有在位 HID，**探测谁在发 0x30**，不依赖白名单 |
| 轴映射 | 每只手柄的 IMU 朝向可能不同，用 `校准体感.bat` 量一次，写进 `betop_config.json` |
| 游戏/模拟器 | 任何支持 DSU 的客户端：[SavageWind](https://github.com/Revivedx/SavageWindRecomp)、Cemu、Dolphin 等 |
| 不支持 | 只认 XInput 的普通 PC 游戏（需要另做 ViGEm 虚拟手柄）；Yuzu/Ryujinx 不消费 DSU |

> SavageWind 只是**已验证的用例之一**。桥本身不知道游戏是什么，只负责
> 「读 HID → 发 DSU」。

## 参数、命名与方案（按设备绑定）

界面顶部用 **①②③④** 切换槽位，每个槽位显示一台手柄。**参数和名称绑定在设备本身**
（唯一键优先级：序列号 → Windows 容器 ID → 路径哈希），所以换 USB 口、拔插、换槽位，
都会自动恢复这台设备自己的配置。

每台设备有 6 个参数：

| 参数 | 含义 | 范围 |
|---|---|---|
| 上下 X 灵敏度 | 俯仰（抬头/低头） | 0.2 ~ 3.0 |
| 左右 Y 灵敏度 | 偏航（左右转身） | 0.2 ~ 3.0 |
| 上↑ 灵敏度 | 只放大「向上」 | 0.2 ~ 3.0 |
| 下↓ 灵敏度 | 只放大「向下」 | 0.2 ~ 3.0 |
| 姿势零点 | 把当前握持角度当作水平 | -90 ~ 90° |
| 平滑 | 低通强度（越大越稳、延迟越大） | 0 ~ 0.95 |

- **名称**：点设备名旁的「重命名」自定义，留空恢复 HID 默认名；
- **方案**：保存当前所有在线设备的「名称 + 参数」；加载时**只恢复当前连接且唯一键匹配的设备**，
  对不上的设备保持自己的配置。方案在 `%LOCALAPPDATA%\SwitchBridge\presets\`；
- **新建方案**：会先把所有在线设备恢复默认，再保存；
- **重置当前槽位 / 重置所有槽位**：分别重置这一台 / 全部在线设备。

数据都在 `%LOCALAPPDATA%\SwitchBridge\`，升级或换 exe 不会丢。

> 日志里的设备唯一标识（CID / SN / PATH）和本机绝对路径会**自动脱敏**，
> 分别替换成短哈希（如 `CID:{#886308}`）和 `<path>`，不会明文落盘。

## 术语约定

| 说法 | 含义 |
|---|---|
| **Pro 模式** | 本项目的叫法：手柄兼容 Switch Pro、会上报 `0x30` 体感报文的模式。2.4G 接收器或有线按 **LB+B+Home** 进入（接收器串仍叫 `BTP-KP20D NS DONGLE`） |
| **官方 NS 档** | 手柄自带的档位名（蓝牙 NS），PC 上实测不出 `0x30` 报文、无法用于体感，与本项目的 Pro 模式不是一回事 |
| **Switch Pro 兼容模式（HID 0x30）** | 更准确的书面说法：按任天堂 Pro 手柄的 HID 报文（input report `0x30`）上报，设备身份 `VID_057E / PID_2009` |
| **硬件 IMU** | 手柄自带的陀螺仪/加速度计数据（相对「软件模拟出来的体感」而言） |

> 注意：**它不是「原生」Switch 模式**。真正的任天堂 Pro 手柄才是原生；
> 北通、8BitDo 这类是**固件模拟**这套协议，所以写「兼容模式」更准确。而且它对 PC
> 并不原生——部分程序（如 SavageWind 的体感层）读它会超时，这正是需要本桥的原因。

## 已验证设备

| 设备 | 连接方式 | VID:PID | 状态 |
|---|---|---|---|
| 北通鲲鹏20（绝尘白） | 2.4G 接收器（Pro 模式，`BTP-KP20D NS DONGLE`） | `057E:2009` | ✅ 完整验证：[SavageWind 0.7.0-beta.1](https://github.com/Revivedx/SavageWindRecomp) 下左右 / 上下 / 灵敏度均正常 |
| 北通鲲鹏20（绝尘白） | USB 有线（`BTP-KP20D NS WIRED`） | `057E:2009` | ✅ 可用，与接收器共用内置参数 |

### 采样质量实测

| 连接方式 | 帧率 | 每帧 3 组 IMU | 有效独立采样 |
|---|---|---|---|
| 北通 2.4G 接收器 | **50.0 Hz** | **100% 完全相同** | **50 / 秒** |
| 北通 USB 有线（Pro 模式） | **50.0 Hz** | **100% 完全相同** | **50 / 秒** |

北通的 50Hz + 重复采样是**固件行为**：有线带宽充足时依然如此，换连接方式不会改善。
这意味着北通的体感细节上限就是 50 个独立样本/秒；软件端的平滑与增益只能修饰，不能增加信息量。

其他设备按「给新设备加 profile」的流程跑一次即可，把生成的 `profiles/*.json` 提交上来就是贡献。

## 方案

```
┌──────────────┐   0x30 报文    ┌──────────────┐   DSU/UDP    ┌────────────┐
│ Switch 模式手柄│ ─────────────▶ │ betop_dsu.py │ ───────────▶ │ 游戏/模拟器 │
└──────────────┘  IMU 原始数据  └──────────────┘  127.0.0.1   └────────────┘
                                                   :26760
```

直接读原始 HID 报文，按 **DSU（Cemuhook）协议**在 `127.0.0.1:26760` 提供数据。
SavageWind 的体感源优先级是 *DSU server takes it first*，会绕过 SDL 那条坏链路。
按键/摇杆/震动仍然走原来的 SDL/XInput 路径，不受影响。

## 使用

**普通用户（下载 Release）**

1. 从 Release 下载 `SwitchBridge-win64.zip`，解压到任意目录（不要只拿 exe，`_internal` 要一起）；
2. 手柄切到 **Pro 模式** 并连上电脑（接收器插好，或 USB 有线）；
3. 双击 **`SwitchBridge.exe`**，点「启动」；
4. 启动游戏，体感来源选 **DSU**（SavageWind：`F1 → 操作 → 体感来源`）；
5. 拉弓、望远镜、体感解谜时倾斜手柄即可。

> 不需要安装 Python，也不需要 `.bat`。首次运行会在 `%LOCALAPPDATA%\SwitchBridge` 生成配置与日志。

**从源码运行（开发者）**

```
python betop_dsu.py
```

或双击 `启动体感桥.bat`。

### 命令行参数（开发者）

| 参数 | 说明 |
|---|---|
| `--list` | 列出当前在位 HID，标出哪些能当 Switch 手柄用 |
| `--port 26760` | DSU 端口，默认 26760（同时跑多个实例时改） |
| `--rate 180` | 每秒向游戏发送的数据包数，默认 180 |
| `--init` | 主动发送 Switch 手柄初始化序列（游戏没开、单独跑桥时用） |
| `--verbose` | 打印客户端连接与订阅事件 |
| `--config x.json` | 指定轴映射配置 |

## 多手柄（DSU 多槽位）

DSU 协议支持 4 个槽位（slot 0~3），本桥会把手柄按接入顺序分配：

- 最多同时服务 **4 只手柄**，每只独立读线程、独立 profile（按 VID/PID + 产品串）；
- 手柄拔掉后槽位自动释放，重新接入会重新分配；
- GUI 里显示成 `①BTP-KP20D ②…` 这样；
- 客户端按槽位订阅，各自只会收到自己那只手柄的数据。

> ⚠️ **SavageWind 只订阅 slot 0**（其 DSU 客户端是单人的），所以多手柄要用在
> **Cemu / Dolphin 这类支持多玩家的 DSU 客户端**上。想在塞尔达里双人玩，需要它的
> Co-op 模组，那条路走 SDL 手柄，与本桥无关。

## 图形界面 / EXE

`SwitchBridge.exe` 是带托盘的应用（PyInstaller **onedir** 打包，exe 约 2.6 MB，整目录约 18 MB）：

![SwitchBridge 界面](docs/screenshot.png)

- **主窗口**：运行状态、①②③④ 槽位标签、设备名（可重命名）、7 项参数（灵敏度、姿势零点、平滑、**陀螺量程**，均可恢复默认）、
  「🎯 自动校验量程」、「⟲ 重置所有槽位」（带确认框）、命名方案栏、启动/停止、实时日志
- **日志**：只保留关键事件（桥启停、设备接入、方案操作、重置、自动校验），界面最多 500 行，文件 1 MB × 3 滚动
- **窗口位置**：退出或隐藏到托盘时记住位置与大小（`ui.json`），下次原样恢复
- **按钮状态**：运行中「启动」禁用，停止时「停止」禁用
- **托盘菜单**：显示窗口、启动、停止、**开机自启（勾选项）**、退出；关闭窗口 = 最小化到托盘
- **开机自启**：窗口里的勾选框和托盘菜单里的勾选项是同一个开关，写入
  `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`，开机时以 `--autostart` 静默启动
- **`--autostart`**：启动后直接开桥并隐藏到托盘
- 首次运行会在 exe 旁边生成 `betop_config.json` 和 `profiles/`
- 只监听 `127.0.0.1:26760`，DSU 数据不出本机

```
dist\SwitchBridge\SwitchBridge.exe              # 窗口 + 托盘
dist\SwitchBridge\SwitchBridge.exe --autostart  # 后台托盘并自动开桥
```

> 为什么用 **onedir** 而不是单文件：PyInstaller 单文件的自解压引导器是被杀毒软件
> 误报的重灾区。onedir 版此外还嵌入了版本信息（`version_info.txt`）和清单
> （`app.manifest`），误报率明显更低。若仍被拦截，请把整个 `SwitchBridge` 目录加入
> 杀软信任区——程序不联网、不写系统目录，只监听本机回环端口。

> 首次运行时 Windows 可能弹一次防火墙提示。因为只绑定回环地址，选「允许」或「取消」都不影响本机游戏使用。

## 构建

本地一键：

```
build.bat        # 建 .venv、装依赖、PyInstaller 打包 → dist\SwitchBridge\SwitchBridge.exe
```

GitHub Actions（`.github/workflows/build.yml`）：push / PR / 手动触发都会构建并打包成
`SwitchBridge-win64.zip` 上传 artifact；打 `v*` 标签时自动创建 Release 并附上该 zip。

## 配置与设备 profile

启动时按「VID/PID + 产品串」自动加载 profile。命名规则：

```
profiles/VID_057E_PID_2009__BTP-KP20D_NS_DONGLE.json   # 鲲鹏20（已验证）
```

第一段是 VID/PID，`__` 后面是 USB 产品串（空格等换成下划线，可用 `--list` 查看）。

加载顺序（后面的覆盖前面的）：

```
内置默认值 → betop_config.json（通用兜底） → profiles/<VID>_<PID>.json → profiles/<VID>_<PID>__<产品串>.json
```

之所以要带产品串：很多 Switch 模式手柄都伪装成 `057E:2009`（鲲鹏20 就是如此），
只按 VID/PID 会让它们共用同一份标定；带产品串后各自一套，互不干扰。

- 没有专用 profile 时，桥会打印「没有该设备的专用配置」，并只用 `betop_config.json`；
- 换新手柄：跑一次 `校准体感.bat`，它会**自动算出映射并写出**对应的
  `profiles/VID_xxxx_PID_yyyy__产品串.json`；
- 也可以用 `--profile xxx.json` 手动指定，方便测试不同映射。

### 给新设备加 profile（自动流程）

1. 手柄切到 **Pro 模式** 并连上电脑；
2. `python betop_dsu.py --list` —— 确认能看到 `★ Switch 体感可用`；
3. 双击 **`校准体感.bat`**，按提示做 5 个动作（约 30 秒）；
4. 脚本自动生成 `profiles/VID_xxxx_PID_yyyy__产品串.json`；
5. 重启体感桥，日志出现 `设备配置: ...` 即表示生效；
6. 进游戏验证，若某个方向反了，把 profile 里对应的 `sign` 取反即可。

> 标定脚本用的是几何关系：**俯仰 = 绕左右轴、偏航 = 绕竖直轴、横滚 = 第三轴**，
> 再套用已验证的符号规则 `(+N, -U, +F)`。这套规则已在鲲鹏20 上验算，
> 与手工调出来的配置完全一致。

### 为什么有的手柄要校准，有的不用？

克隆实现（如鲲鹏20 的 NS 接收器）的典型特点：

- `0x30` 报文 64 字节，约 50 Hz；
- 每帧 3 组 IMU 是同一采样复制 3 份；
- IMU 朝向与 Switch 标准不同（装反了）。

「校准」只解决**轴向**问题；「采样重复、频率低」是架构问题，靠桥绕开 SDL 解决。
`betop_config.json` 因此写成**标准轴向**的通用默认值，规范手柄接上即用；
非标准设备（如鲲鹏20）则由 `profiles/` 里的专属配置覆盖。

`betop_config.json` 当前是标准轴向的通用默认值：

```json
{
  "gyro_sign":  [1, 1, -1],
  "gyro_order": [0, 2, 1],
  "accel_sign":  [-1, 1, -1],
  "accel_order": [0, 2, 1],
  "yaw_gain": 1.0,
  "lean_gain": 0.0,
  "invert_stick_y": true,
  "mac": "000000000000"
}
```

含义：把原始 `(gx, gy, gz)` / `(ax, ay, az)` 逐轴乘 `sign`，再按 `order` 重排成
DSU 的 `(pitch, yaw, roll)` / `(accel X, Y, Z)`。等价于：

```
陀螺仪 -> (gx, -gz, gy)      加速度 -> (-ax, -az, ay)
```

鲲鹏20 因为 IMU 转了 90°，它的 profile 是另一套：

```
陀螺仪 -> (-gy, -gz, gx)     加速度 -> (-ay, -az, ax)   （yaw_gain = 2.0）
```

调参项：

- `yaw_gain`：水平转向增益。规范手柄用 `1.0`；鲲鹏20 的偏航幅度只有侧倾的 1/5，profile 里放大到 `2.0`。
- `lean_gain`：**旧版 SavageWind 专用补丁**。0.7.0-beta.1 没有「倾斜转向」菜单，这里用重力方向
  把侧倾换算成绕世界竖直轴的转向；游戏自带该功能（Nightly / 后续版本）时保持 `0`。
  其他 DSU 客户端不需要它，保持 `0` 即可。
- `*_order` / `*_sign`：轴序与符号，一般不用动。
- `invert_stick_y`：摇杆 Y 轴方向（DSU 约定 Y 向上为正）。

> ⚠️ 上面这套数值是**针对本机这只鲲鹏20（KP20D 接收器）标定的**。换手柄请重跑
> `校准体感.bat`，按 `calibration.txt` 的结论改 `*_order` / `*_sign`。

**配置改完 5 秒内自动热加载**，不用重启桥，也不用退出游戏。

### 陀螺量程（gyro_dps）

`gyro_dps` 决定原始读数换算成 °/s 的比例，填错会让所有转动按比例失真（容易转过头、停下后镜头可能还会自己偏移）。

- 通用默认 **2000**；北通鲲鹏20绝尘白内置 **1000**；
- 优先级：设备设置 > profile > 通用默认；
- 不确定时可以点界面上的「自动校验量程」测量（三轴各 10 秒），结果仅供参考，最终按实际体验微调。

### 内置参数（北通鲲鹏20绝尘白）

本项目就是基于 **北通鲲鹏20绝尘白** 开发并验证的，因此软件内置了这款手柄的型号参数：
`profiles/VID_057E_PID_2009__BTP-KP20D_NS_DONGLE.json`（2.4G 接收器）与
`profiles/VID_057E_PID_2009__BTP-KP20D_NS_WIRED.json`（USB 有线），包含校准好的轴映射、
左右增益和陀螺量程（`gyro_dps = 1000`）。

- 首次运行会复制到 `%LOCALAPPDATA%\SwitchBridge\profiles\`；
- 识别到该手柄时自动匹配，**无需手动校准**；
- 当前方案为空时，日志会提示“识别到北通鲲鹏20绝尘白，将加载预设参数”；
- 其他手柄走通用配置（默认量程 2000），可用界面上的「自动校验量程」测量。

## 自检

```bash
python tools/dsu_probe.py      # 校验版本/端口/体感包格式与 CRC，并显示实时期望值
python tools/imu_capture.py 5  # 只读抓 5 秒原始 IMU 到 captures/*.csv
```

`dsu_probe.py` 正常应输出 `magic=b'DSUS' ... crc=OK ✓`，并显示
`accel=(0,0,1.02) g`（静止平放时）。

## 排错

| 现象 | 处理 |
|---|---|
| 游戏 Motion source 显示 none | 桥没起来 / 端口被占：看桥窗口是否打印 `DSU 服务已监听` |
| 日志出现 `[dsu] disconnected: motion timeout` | 桥被关闭或崩溃，重启 `启动体感桥.bat` |
| 有体感但方向反了 | 改该设备 profile 里对应的 `sign`（找不到就用 `--profile` 指定） |
| 有体感但太灵敏/太迟钝 | 游戏内 Options > Controls 的 Motion sensitivity |
| 想确认手柄原始数据 | `python tools/imu_capture.py 5`，转动时 gyro 峰值应明显 > 0 |
| 杀毒软件拦截/删除 exe | PyInstaller 产物的常见误报。把 `SwitchBridge` 整个目录加入信任区；或直接从源码运行 `python gui.py` |
| 托盘图标不见了 | 任务栏右下角「^」里找；程序未退出（可在任务管理器确认 `SwitchBridge.exe`） |
| 开机自启没生效 | 检查 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 下是否有 `SwitchBridge` 项；或重新勾选一次 |

## 更新记录

### 0.8.5

- 构建排除 `numpy`，发布包体积从 66.7 MB 降到 42.2 MB（功能不变）

### 0.8.4

- **陀螺量程改为每设备可配**（`gyro_dps`）：通用默认 2000，北通鲲鹏20 内置 1000；
  修复“体感移动后停下，镜头还会自己回正/偏移”的问题
- **自动校验量程**：按 X / Y / Z 三轴各采集 10 秒，日志单行读秒；结果与当前值偏差超过 ±25% 不采用；可随时停止
- **方案**：新建 / 另存为不再重置参数；没有手柄时禁止新建
- **界面**：新增「陀螺量程」滑块和「自动校验量程」按钮；「重置所有槽位」带确认框；记住窗口位置与大小
- **日志**：精简为关键事件，界面最多 500 行，文件 1 MB × 3 滚动；桥到界面的队列上限 2000 条，防止卡顿时堆积
- **内置北通鲲鹏20绝尘白参数**：识别到该手柄且当前方案为空时，日志提示“将加载预设参数”

## 文件

```
betop_dsu.py            体感桥主程序（HID 读取 + DSU 服务端，CLI）
gui.py                  GUI + 托盘入口（SwitchBridge.exe 的源码）
betop_config.json       通用轴映射配置（热加载）
profiles/               按 VID/PID + 产品串的设备标定
assets/                 图标（icon.ico / icon.png / tray.png）
build.bat               本地一键打包
SwitchBridge.spec       PyInstaller 配置
.github/workflows/      GitHub Actions（自动构建 exe + Release）
启动体感桥.bat           无界面运行体感桥
校准体感.bat             运行轴标定（约 30 秒，结果写 calibration.txt）
calibration.txt         最近一次标定结果
tools/calibrate.py      轴标定脚本（自动生成设备 profile）
tools/imu_capture.py    原始 IMU 抓包（只读，诊断用）
tools/dsu_probe.py      DSU 协议自检客户端
```

## 后续可扩展

- **真 Pro 手柄的自动握手**：目前 `--init` 只在命令行可用，GUI 未暴露；真 Switch Pro 手柄
  开机先发 `0x3F`，需要先握手才会切到 `0x30`；
- **ViGEm 虚拟手柄输出**：让只认 XInput 的程序（RetroArch、老游戏）也能用（无体感）；
- **虚拟 Switch HID 设备**：让 yuzu / Ryujinx 这类不消费 DSU 的模拟器也能吃到校准后的体感
  （需要内核态虚拟 HID 驱动，工程量大）；
- 死区 / 陀螺零偏自动校准等进一步滤波。

## 官方 NS 档（蓝牙）：实测不可用（已排除代码因素）

先后两次实测，第二次修掉了写入代码的 bug，结论如下。

**已修复的自身 bug**：`HidDevice.write()` 在 `FILE_FLAG_OVERLAPPED` 句柄上把
`lpOverlapped` 传成了 `NULL`，导致所有写入恒返回 `ERROR_INVALID_PARAMETER (87)`。
改为独立 `OVERLAPPED` + 事件 + `GetOverlappedResult` 后，写入变为
`ok=True, err=0, n=64`。因此此前“设备拒绝写入”的判断作废。

**修复后的实测（蓝牙 NS 档，已配对）**：

| 检查 | 结果 |
|---|---|
| HID 集合数量 | 1 个 |
| UsagePage / Usage | `0x0001 / 0x0004`（**Joystick，通用摇杆**） |
| Input / Output / Feature 长度 | `64 / 64 / 0` |
| Input ValueCaps / ButtonCaps | 7 / 3 |
| 发送 `0x02` / `0x03 0x30` / `0x40`（49/64、CRC 开/关） | 写入成功，**无 `0x21` 应答** |
| 按住按键 + 推摇杆 12 秒 | **0 个输入报文** |
| 手柄指示灯 | 持续闪烁（未完成绑定） |

真 Switch Pro 蓝牙应是 `Usage=0x05`、报告 ID `0x30/0x21/0x3F`、长度 `362/49`。

**结论**：该固件的蓝牙 NS 档在 PC 上只枚举出一个通用 HID 摇杆集合，既没有
Switch 厂商报文，也没有可用的输入流；这不是 Windows BT HID / 用户态 API 的限制
，也不是本项目的代码问题（写入已修好并验证）。
日常使用请走 **2.4G 接收器 + Pro 模式**。

复测脚本保留：`python tools/bt_switch_init.py`（需先配对蓝牙 NS 档）。

## 代码来源声明

**本项目的代码全部由 AI 生成**，作者只做了功能验证和简单测试：

- 没有经过完整的代码审计、安全审计或代码评审；
- 可能存在尚未发现的问题，请自行评估使用风险；
- **如果你不信任 AI 生成的代码，请直接忽略本项目。**

## 许可证

本项目以 **GNU General Public License v3.0（GPL-3.0）** 发布，完整条款见 [LICENSE](LICENSE)。

Copyright (C) 2026 SQJCS

这意味着你可以自由地使用、修改、分发本项目（包括商业用途），但**分发修改后的版本时，必须同样以 GPL-3.0 开源并提供完整源代码**。

> 如果你希望同时允许「GPL 的后续版本」（GPL-3.0-or-later），把各源码文件头部的
> `SPDX-License-Identifier: GPL-3.0-only` 改成 `GPL-3.0-or-later` 即可。

本项目未包含任何游戏本体文件、密钥或第三方受版权保护的资源；SavageWind Recomp 与本项目无隶属关系。

