# 北通鲲鹏20（绝尘白）体感适配

让北通鲲鹏20 在 **SavageWind Recomp（PC 版旷野之息）** 以及其他支持 DSU 的模拟器里
用上原生体感（陀螺仪瞄准 / 体感解谜）。

## 问题本质

鲲鹏20 切到原生 Switch 模式后，会伪装成任天堂 Pro 手柄（`057E:2009`，
硬件串 `BTP-KP20D NS DONGLE`）。它的 IMU 数据放在 HID 的 **0x30 报文**里，
每帧 3 组采样。

- 旧版 yuzu 走的是**原生 HID 握手**，所以能读到体感；
- SDL3（SavageWind、新版模拟器用的）对这只"克隆 Pro 手柄"的 motion 通道不稳定：
  SavageWind 日志里表现为反复 `SDL motion timeout` → `no controller sensors`；
- 而且这只接收器每帧的 3 组 IMU **完全相同**（真 Pro 是 3 个不同时刻的采样），
  会让 SDL 的时间戳推算漂移（日志里 0.74~1.5 倍时钟偏差）。

## 方案

```
┌──────────────┐   0x30 报文    ┌──────────────┐   DSU/UDP    ┌────────────┐
│ 鲲鹏20(NS模式)│ ─────────────▶ │ betop_dsu.py │ ───────────▶ │ SavageWind │
└──────────────┘  原生 IMU 数据  └──────────────┘  127.0.0.1   └────────────┘
                                                   :26760        优先使用 DSU
```

直接读原始 HID 报文，按 **DSU（Cemuhook）协议**在 `127.0.0.1:26760` 提供数据。
SavageWind 的体感源优先级是 *DSU server takes it first*，会绕过 SDL 那条坏链路。
按键/摇杆/震动仍然走原来的 SDL/XInput 路径，不受影响。

## 使用

1. 手柄用 **NS 模式接收器** 连上电脑（设备管理器里是 `Pro Controller` / `057E:2009`）。
2. 双击 **`启动体感桥.bat`**（或 `python betop_dsu.py`）。
3. 启动游戏。进 **Options > Controls > Motion source**，应显示 **DSU**。
4. 拉弓（ZR）、开望远镜、体感解谜时倾斜手柄即可。

命令行参数：

| 参数 | 说明 |
|---|---|
| `--rate 180` | 每秒向游戏发送的数据包数，默认 180（手柄原始 60Hz×3） |
| `--init` | 主动发送 Switch 手柄初始化序列（游戏没开、单独跑桥时用） |
| `--verbose` | 打印客户端连接与订阅事件 |
| `--config x.json` | 指定轴映射配置 |

## 配置 `betop_config.json`

当前默认值是实测可用的组合：

```json
{
  "gyro_sign":  [1, -1, -1],
  "gyro_order": [1, 2, 0],
  "accel_sign":  [1, -1, -1],
  "accel_order": [1, 2, 0],
  "yaw_gain": 2.0,
  "lean_gain": 0.0,
  "invert_stick_y": true,
  "mac": "000000000000"
}
```

含义：把原始 `(gx, gy, gz)` / `(ax, ay, az)` 逐轴乘 `sign`，再按 `order` 重排成
DSU 的 `(pitch, yaw, roll)` / `(accel X, Y, Z)`。等价于：

```
陀螺仪 -> (-gy, -gz, gx)      加速度 -> (-ay, -az, ax)
```

标定得到的原始轴与手势对应：

| 手势 | 原始轴表现 | 平放 |
|---|---|---|
| 前端上抬 / 下压 | `gy` 负 / 正 | `az = +1g`（+Z 朝上） |
| 左右转 / 侧倾 | `gz` / `gx` | |

调参项：

- `yaw_gain`：水平转向增益。手柄的偏航原始幅度只有侧倾的 1/5，默认放大 2 倍；嫌慢调到 3~4，嫌快调到 1。
- `lean_gain`：模拟「倾斜转向」（把侧倾换算成转向）。新版游戏自带该选项，保持 0；老版本想试试可调到 ±1。
- `*_order` / `*_sign`：轴序与符号，一般不用动。
- `invert_stick_y`：摇杆 Y 轴方向（DSU 约定 Y 向上为正）。

**配置改完 5 秒内自动热加载**，不用重启桥，也不用退出游戏。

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
| 有体感但方向反了 | 改 `betop_config.json` 的 `gyro_sign` |
| 有体感但太灵敏/太迟钝 | 游戏内 Options > Controls 的 Motion sensitivity |
| 想确认手柄原始数据 | `python tools/imu_capture.py 5`，转动时 gyro 峰值应明显 > 0 |

## 文件

```
betop_dsu.py            体感桥主程序（HID 读取 + DSU 服务端）
betop_config.json       轴映射配置（热加载）
启动体感桥.bat           双击运行体感桥
校准体感.bat             双击运行轴标定（约 30 秒，结果写 calibration.txt）
calibration.txt         标定结果
tools/calibrate.py      轴标定脚本（5 个动作，自动量出原始轴）
tools/imu_capture.py    原始 IMU 抓包（只读）
tools/dsu_probe.py      DSU 协议自检客户端
```

## 后续可扩展

- 其他模拟器（Cemu/Ryujinx 等）同样支持 DSU，桥可以共用；
- 如需在游戏关闭时也能用，加 `--init` 让桥自己完成 Switch 手柄初始化握手；
- 可加低通滤波 / 死区 / 陀螺仪零偏校准（目前是原始数据直通 + 游戏内灵敏度）。

## 许可证

本项目以 **GNU General Public License v3.0（GPL-3.0）** 发布，完整条款见 [LICENSE](LICENSE)。

Copyright (C) 2026 SQJCS

这意味着你可以自由地使用、修改、分发本项目（包括商业用途），但**分发修改后的版本时，必须同样以 GPL-3.0 开源并提供完整源代码**。

> 如果你希望同时允许「GPL 的后续版本」（GPL-3.0-or-later），把各源码文件头部的
> `SPDX-License-Identifier: GPL-3.0-only` 改成 `GPL-3.0-or-later` 即可。

本项目未包含任何游戏本体文件、密钥或第三方受版权保护的资源；SavageWind Recomp 与本项目无隶属关系。

