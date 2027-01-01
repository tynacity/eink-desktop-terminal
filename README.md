# 桌面墨水屏终端

把课程、日程、待办和电脑负载显示在一块 5.83 英寸黑白墨水屏上。Windows 端通过 USB 连接 ESP32，课表和日程保存在本机。电脑端可以独立查看课表，也可以通过命令行预览画面、传图和查询设备状态。

![示例课表在 648×480 墨水屏上的画面](examples/timetable-preview.png)

控制台默认汇总当前 Windows 用户在各项目的 Codex 桌面主对话。墨水屏刷新冷却结束后显示最新状态。三个图标均为本项目原创的 56×56 黑白像素图。

| 无动态 | 工作中 | 需要确认 |
| --- | --- | --- |
| ![闭眼休息](desktop/avatars/idle.png) | ![正在执行指令](desktop/avatars/working.png) | ![问号气泡](desktop/avatars/confirm.png) |

## 在电脑上试用

在 Windows PowerShell 中进入仓库根目录。以下命令使用 Python 3.14 创建虚拟环境。

```powershell
py -3.14 -m venv desktop/.venv
$python = ".\desktop\.venv\Scripts\python.exe"
& $python -m pip install -r desktop/requirements.txt
& $python agenda/agendactl.py import examples/timetable.json
& $python agenda/agendactl.py screen --at 2026-11-28T09:30
```

示例使用虚构的「星桥工坊」课表。上面的查询会返回正在陶艺室上的「陶土塑形」，下一节是周一的「版画入门」。要在今天的页面试用，可复制示例 JSON，将 `term.start_date` 改为本周一，再从终端的「导入课表」选择自己的文件。日期按北京时间计算。

可在课表 JSON 的 `term` 中添加 `"vacation_start": "2027-01-03"`，填写本学期放假的第一天。结课后，联机首页和新导出的单日课表按北京时间显示「还有几天放假」，当天显示「今天放假」。未设置日期或放假日已过时，结课标题下方留空。该日期不改变教学周范围。

- 运行 `& $python desktop/app.py` 打开桌面终端。首页是「清单」。「清单」和「日历」共用顶部的输入框，切换时会保留草稿。只输入名称按回车即可加入清单，点「日期与重复…」可以加时间或重复规则。按 Ctrl+N 可回到输入框。
- 从左侧进入「日历」或「设备总览」。也可以用 `--page agenda`、`--page device` 直接打开。旧入口 `agenda/app.py` 仍会打开课表。
- 运行 `& $python desktop/app.py --compact` 打开「今日小窗」，查看当前和下一项安排、时间及地点，可以置顶。点「周课表」回到完整窗口。
- 只想生成预览，可运行 `& $python desktop/einkctl.py preview --dashboard --dashboard-style timetable --output desktop/output/preview-example.png`。
- 连接设备后，用 `& $python desktop/einkctl.py status` 查看串口和冷却状态。用 `& $python desktop/einkctl.py --help` 查看传图、自动更新等命令。分享诊断信息前，请先隐去本机路径、日程和设备名称。
- 图片排队时，用 `einkctl restore` 或点击「返回电脑状态页」可以撤下图片。已经开始传图时会先传完，冷却后再读最新课表、待办和 Codex 状态。
- 拔线前，点击「安全拔出」或运行 `& $python desktop/einkctl.py eject`。看到「可以拔出」或 `safe_to_unplug: true` 后即可拔线。尚未确认时可点「重新检查」。重新接入后，点击「恢复连接」或运行 `& $python desktop/einkctl.py resume`。程序会恢复之前的更新方式，继续遵守刷新间隔。暂停期间仍可编辑和预览。

待办、课表和设备操作共用一个桌面窗口。勾选待办会移到「已完成」，取消勾选即可还原。选中普通待办，点击「安排日期…」可把它排入日历。双击清单中的事项可修改名称或安排。快速输入支持 100 字，桌面可保留超过六条待办。原有待办和完成状态会沿用。桌面和 CLI 直接读取同一份本地数据，用 `--data-dir` 单独打开的课表使用指定目录。

联机首页的「待办」数字与桌面清单的「未完成」一致，包含有日期和无日期的个人事项。课程单独显示。带日期的事项按时间排列，无日期的待办在右栏优先选未完成项，最多选六条、列出前三项。「已完成」显示整个清单的进度。有未完成的无日期待办时，首页展开右栏。勾完最后一条后，「接下来」铺满整行，右上角仍显示整个清单的未完成总数。两种布局都在冷却结束后的第一个整分钟切换。离线课表包沿用原有待办顺序。

V2 首页可以按自然分钟更新。安装支持分钟局刷的接收固件，在控制台选择「首页每分钟更新」，或运行以下两条命令。

```powershell
& $python desktop/einkctl.py settings set --dashboard-style timetable --refresh minute
& $python desktop/einkctl.py follow
```

时钟、待办和 Codex 状态在整分钟合并更新。首次全刷建立底图，最多局刷五次，第六分钟全刷。换日期、课程状态、版式或大幅修改页面会提前请求全刷，等待全刷间隔结束后显示最新安排。底部三条性能条只随全刷更新，显示本周期 CPU、GPU 的平均值、括号内的峰值以及当时的内存用量。`status` 的 `minute_refresh` 可查看次数与下一整分钟。

接入兼容的温湿度传感器后，联机首页在日期旁显示温度和相对湿度。每次全刷前读取一次，局刷期间保持原值。没有有效读数时，该区域留空。运行 `einkctl status` 可在 `last_environment` 中查看最近确认上屏的读数和测量时间。查看状态和生成预览都不会触发测量。离线课表不显示温湿度。

在控制台取消「显示外边框」，或运行 `einkctl settings set --no-dashboard-border`。联机首页在下一次全刷时应用设置。新版主板绘制的离线学期课表和新导出的单日页面均不画外框，保留分隔线和待办勾选框。

个人终端的 `agendactl todo list` 返回固定 ID，可用 `agendactl todo done ID` 勾选。控制台的 `einkctl todo done 1` 沿用从 1 开始的列表序号。两套 CLI 都支持 `list/add/edit/done/undo/remove`。

### 可选的外设电量

默认不读取外设电量。接好接收器后，运行以下命令查看候选设备。列表会显示本机设备的产品名和 USB 编号，请勿直接公开。接口匹配只代表设备可以列出，开启前请确认设备支持相应的电量读取协议。

```powershell
& $python desktop/einkctl.py peripherals list
```

从列表中找到要使用的设备，将下例的 `1234:5678` 换成它的 `usb_id`。鼠标使用 `mouse`，耳机使用 `headset`，两者分别设置。一次只连接一个同类型、同编号的接收器。

```powershell
& $python desktop/einkctl.py peripherals enable mouse 1234:5678
```

设置保存在当前用户的 `%LOCALAPPDATA%\EInkDesktopTerminalCommunity\peripherals.json`，只记录设备类型、USB 编号和产品名。使用 `peripherals disable mouse` 或 `peripherals disable headset` 移除对应配置。设置在下次读取时生效。没有唯一匹配的接收器时会跳过读取。

联机首页右下角的电量圆环分十格，每格代表 10% 电量，不足一格按一格显示。0% 显示空环，未配置或读不到电量时显示带斜杠的图标。离线课表不显示电量。`einkctl status` 的 `batteries` 中可查看电量和读取时间，`last_known` 表示上次成功读到的电量。

### 循环与递进日程

在任一视图输入名称，点「日期与重复…」选择重复方式，首次时间按北京时间填写。命令行也可以统一使用 `agendactl add "名称"`，有日期时加上 `--at "2027-01-01 09:00"`。

- **每日递进**适合分步任务。填入总步数，清单和日历都会显示 D1。任一边勾完，D1 留在完成记录，D2 排在次日的同一时间。漏做时保留原步骤，补做后次日继续。提前完成时，下一步保留原定间隔。完成最后一步后结束，在「已完成」里可以从最近一步起撤销。
- **每月固定日**沿用首次日期和时间。例如从 1 月 31 日开始，二月取月底，三月仍在 31 日。勾选只完成当期。双击名称可修改整组，完成记录按期保留。
- 选中「到点在电脑上提醒我」后，桌面终端运行时（含系统托盘）会发出 Windows 通知。单次安排到点提醒一次，每日任务到点仍未完成时每天提醒一次。每月事项每期提醒一次，重开终端时补最近到期且尚未提醒、未完成的一期。点击通知可打开相应日期。联机墨水屏随原刷新队列显示最新安排。

命令行用 `event add "速写练习" --at "2027-01-01 09:00" --repeat progress --steps 3` 创建递进任务，用 `--repeat monthly` 创建每月日程。循环日程默认开启提醒，可加 `--no-remind` 关闭。`event list` 返回的 `id`（如 `3/1`）用于 `event done` 和 `event undo`，`series_id` 用于修改或删除整组。`event list --date YYYY-MM-DD` 查看指定日期。

## 离线课表

在控制台的「画面与更新 → 离线课表」选择「同步学期课表和待办」，再点「开始离线显示」。主板会保存已确认日期内的课程、教室和待办，自行走分、跨天换课。连排课的课间继续显示上课中。「预览离线首页」和实屏使用同一个黑白绘图程序。

```powershell
& $python desktop/einkctl.py offline sync
& $python desktop/einkctl.py offline start
& $python desktop/einkctl.py offline status
& $python desktop/einkctl.py follow
```

同步后，联机首页会检查个人终端的课表和待办变更。内容相同会复用已存版本。「写入课表文件」安装指定文件，并结束对个人终端的自动同步。主板需要持续供电，重新上电后等待电脑校时。离线首页最多连续局刷五次，大幅变化和第六次更新遵守全刷间隔。

已同步学期课表后，使用「跟随 Codex 到墨水屏」时，控制台在连接和跟随期间自动校时，也会在等待刷新时同步课表变更。主板持续供电且 150 秒没有收到控制台联系时，会在允许全刷的分钟切回离线课表。控制台重连后自动接回联机首页。主动点「暂停自动更新」或「安全拔出」会保留当前画面。「开始离线显示」可手动进入离线模式，再点「跟随 Codex 到墨水屏」可返回。`offline status` 会读回设备时间和当前模式。

可用 `offline export-term --output term.einkterm` 导出学期文件，再用 `offline simulate term.einkterm --at 2026-12-07T14:00 --output preview.png` 预览指定时刻。源码版在 Windows 上先运行 `desktop/build-term-preview.ps1`，需要 MinGW-w64 g++。控制台安装包包含预览组件。

### 单日课表文件

`offline export` 把指定日期的课前、上课和课后画面存入一个文件。页面保留课程、教室、最近同步的待办和同步时间。连排课程在课间继续显示「正在上课」。导出后可以关闭个人终端，把文件带到另一台电脑模拟换页。

```powershell
& $python desktop/einkctl.py offline export 2026-12-07 --output monday.einkday
& $python desktop/einkctl.py offline simulate monday.einkday --at 2026-12-07T09:30 --output monday.png
& $python desktop/einkctl.py offline install monday.einkday
& $python desktop/einkctl.py offline start
& $python desktop/einkctl.py offline status
```

日期和换页时间使用北京时间。将示例日期换成需要显示的那天。模拟时可用 `--start` 指定起点，用 `--interval` 指定全刷间隔，默认 180 秒。

在控制台「画面与更新 → 离线课表」可写入文件、开始显示、读取设备状态。设备最多保存一天 18 页。写入和校验全部完成后才替换原课表。开始时电脑会校时，随后可以关闭控制台。设备持续供电时，在课程开始或结束后的可刷新分钟显示最新一页。页面上的时间是最近同步时间。待办沿用写入时的内容。

`offline status` 会读回设备实际显示的页面起点 `page_from`、完成时间 `displayed_at`、校验值 `displayed_crc32` 和剩余等待秒数 `retry_after_s`。时间字段是 Unix 秒，0 表示尚无记录。用 `follow` 恢复联机首页，电脑会遵守设备剩余的刷新间隔。「安全拔出」会暂停换页。完全断电会保留课表和纸面，重新供电后用 `offline start` 校时。当天结束后保留最后一页。

全刷和待机功率的测量方法见[离线功耗观察单](hardware/离线功耗观察单.md)。

## Codex 状态

控制台默认汇总当前 Windows 用户的 Codex 桌面主对话。命令行、IDE、子任务和归档对话不参与汇总。多个对话同时活动时，优先呈现「需要确认」，其后是「工作中」。控制台随事件更新，V2 首页在整分钟显示最新头像。

在提问卡里提交回复后，只有对应的提醒会消失。普通聊天消息不会清除待答提醒。只点「跳过」时，提醒会保留到本轮结束或中断。

`einkctl status` 中的 `codex.scope`、`project`、`working_threads`、`waiting_threads` 和 `pending_questions` 分别给出范围（`machine`）、当前显示对话的目录、工作对话数、仍有待答提醒的对话数和问题数。`last_displayed_codex` 是实屏最近确认的头像。

如需观察各项目的权限检查，可将下列处理器并入当前用户的 Codex 配置（默认 `~/.codex/hooks.json`），把 `<项目目录>` 换成本仓库的绝对路径，路径分隔符用 `/`，再到 Codex 的 Hooks 设置中审查并信任。脚本仅在本机保存最近一次检查的会话、轮次和时间。CLI 的 `codex.permission_observed_at` 显示当前所选对话本轮的观察时间。自动审核也会触发权限检查，问号按上面的待答提醒规则显示。[Codex Hooks](https://learn.chatgpt.com/docs/hooks)

```json
{
  "hooks": {
    "PermissionRequest": [{
      "hooks": [{
        "type": "command",
        "command": "py -3 -I \"<项目目录>/desktop/codex_hook.py\"",
        "async": true,
        "timeout": 5
      }]
    }]
  }
}
```

## 查询错误码

两个 CLI 共用一份离线错误码目录。每条记录包含稳定的 `code`、中文说明 `summary` 和处理建议 `action`。在上面创建的 PowerShell 环境中，可以查询单个代码，也可以列出全部代码。

```powershell
& $python desktop/einkctl.py errors AGENDA-001 | ConvertFrom-Json
(& $python agenda/agendactl.py errors | ConvertFrom-Json).codes | Format-Table code,summary,action -Wrap
```

| 情况 | 控制台的处理 |
| --- | --- |
| 课表读取超时（`AGENDA-001`）或数据库被占用（`STORE-003`） | 保留屏上的上一张画面。自动跟随约 5 秒后重新读取。 |
| 冷却中（`CTL-002`） | `retry_after_s` 给出还要等待的秒数。 |
| 已发送但缺少匹配的设备回执（`FRAME-001`） | 返回 `unconfirmed`，保留刷新保护间隔。 |
| 设备已确认，本地记录保存失败（`STORE-007`） | 返回 `confirmed` 和 `warning`，可以检查电脑的输出目录。 |

脚本先读 `status` 判断操作结果，再用 `code` 查原因。查询控制台状态时，`last_issue` 会给出最近一次生成或发送画面的问题，下一次成功确认后清除。未到开课周、当天没课和已结课都是正常的课表状态。`agendactl` 将查询结果写入标准输出，将错误 JSON 写入标准错误。

## 硬件和固件

本项目适配佳显 ESP32-L、DESPI-C02 和 GDEY0583T81（648×480 黑白屏）。断电后按同名引脚连接两块板，DESPI-C02 的 RESE 开关拨到 0.47 档，再连接屏幕排线。接线和排线方向详见[转接板说明](https://www.good-display.cn/product/505.html)。

| 转接板 | BUSY | RES | D/C | CS | SCK | SDI | GND | 3.3V |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ESP32-L | GPIO13 | GPIO12 | GPIO14 | GPIO27 | GPIO18 | GPIO23 | GND | 3.3V |

1. 从[佳显官网](https://www.good-display.cn/companyfile/851.html)下载 GDEY0583T81 的 ESP32 示例，解压版本 `A32-GDEY0583T81-FP4G-V2.0`。查找其中的 `GDEY0583T81_Arduino` 文件夹。
2. 运行下面的命令，将第一行参数换成该文件夹的路径。脚本会核对四个驱动文件的 SHA-256，在本地副本中应用 BUSY 超时保护和局刷上一帧适配。生成的文件在 `firmware/src/vendor/`。
3. 编译使用 PlatformIO Core。构建产物位于 `firmware/.pio/build/esp32-l/`。需要写入开发板时，连接设备，关闭占用串口的程序，再运行 `pio run -d firmware -t upload`。

```powershell
& $python firmware/prepare_driver.py ".\GDEY0583T81_Arduino"
pio run -d firmware
```

串口协议、刷新模式和帧编码见[协议说明](protocol/specification.md)。

## 源码和许可

`agenda/` 包含课表页面、日程和课表 CLI。`desktop/` 包含统一桌面窗口、画面渲染、Codex 状态和串口传输。课表数据库和运行记录分别存放在 `agenda/data/` 和 `desktop/output/`，Git 会忽略这两个目录。

本仓库的自有源码、示例和图标采用 [MIT 许可证](LICENSE)。图标可用 `& $python tools/draw_icons.py` 重新生成。佳显驱动由使用者从厂家单独获取。Python 依赖由各自许可证覆盖；分发含 PySide6 的 Windows 二进制包时，请参阅 [Qt 的 LGPL 分发说明](https://www.qt.io/development/open-source-lgpl-obligations)。
