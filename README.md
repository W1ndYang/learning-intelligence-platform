# 飞书聊天事件采集器

用于采集企业自建应用机器人的实时事件，补采群信息、成员、历史消息和
消息资源，并写入 SQLite 做幂等存储。当前还包含中心数据库一期：

- Excel/CSV 人员名册；
- 新群接入任务；
- 飞书私聊确认卡片；
- 学生、教学老师、负责教务和群聊关系；
- 按人员归属查询消息；
- 非 AI 消息标准化；
- 业务审计和版本化数据库迁移。

## 首次运行

在 PowerShell 中进入本目录：

```powershell
.\setup.ps1
.\save-credentials.ps1
.\start.ps1
```

首次运行 `save-credentials.ps1` 时输入一次 App ID 和 App Secret。凭证默认
保存到：

```text
%APPDATA%\FeishuChatCollector\credentials.xml
```

App Secret 使用 Windows DPAPI 加密，不以明文写入项目、脚本或 `.env`。
凭证文件只能由当前 Windows 用户在当前电脑上解密。之后运行
`start.ps1` 和 `sync.ps1` 时会自动读取，不再重复询问。

凭证维护：

```powershell
# 更新或覆盖凭证
.\save-credentials.ps1

# 删除已保存凭证
.\remove-credentials.ps1

# 临时忽略已保存凭证并手动输入
.\start.ps1 -PromptCredentials
.\sync.ps1 -PromptCredentials
```

如果移动到另一台电脑、改用其他 Windows 用户或在飞书后台重置 App Secret，
需要重新运行 `save-credentials.ps1`。

启动后会同时执行：

- 长连接接收实时事件；
- 原始事件追加到 `events/events.jsonl`；
- 结构化数据写入 `data/feishu.db`；
- 默认每 30 分钟补采最近 48 小时历史消息；
- 自动同步群成员和下载尚未保存的媒体。

常用启动参数：

```powershell
# 默认：每 30 分钟补采，回看 48 小时
.\start.ps1

# 每 10 分钟补采，回看最近 24 小时
.\start.ps1 -SyncMinutes 10 -LookbackHours 24

# 保持实时采集，但关闭自动补采
.\start.ps1 -SyncMinutes 0

# 自动补采消息，但不自动下载媒体
.\start.ps1 -NoAutoDownload
```

## 历史消息与资源同步

实时链路验证后，在另一个 PowerShell 窗口运行：

```powershell
.\sync.ps1
```

默认行为：

- 从 `events/events.jsonl` 自动发现群 `chat_id`；
- 补采最近 7 天历史消息；
- 保存群信息和群成员；
- 尝试下载图片、语音、视频和文件；
- 使用 `message_id` 合并去重。
- 同步写入 `data/feishu.db`。

输出保存在：

```text
archive/<chat_id>/
├── chat.json
├── members.json
├── messages.jsonl
├── resources.json
└── media/
```

常用命令：

```powershell
# 指定群
.\sync.ps1 -ChatId oc_xxx

# 补采最近 30 天
.\sync.ps1 -Days 30

# 仅补采消息，不下载资源
.\sync.ps1 -NoDownload

# 列出机器人所在群
.\sync.ps1 -ListChats

# 遍历接口可见的全部历史消息
.\sync.ps1 -AllHistory
```

注意：飞书官方文档当前注明，消息资源下载接口在外部群可能返回
`234009`（暂不支持在外部群中进行本操作）。同步工具会继续保存历史
消息和资源 Key，并把每次下载结果或错误码记录到 `resources.json`。
当前测试租户的外部群已实测下载成功；实际能力仍以每个租户的接口返回为准。

## SQLite 数据库

数据库文件：

```text
data/feishu.db
```

主要表：

- `events`：原始事件索引，以 `event_id` 去重；
- `chats`：群信息和机器人是否仍在群内；
- `members`：群成员、租户标识、外部成员标识和在群状态；
- `messages`：统一后的实时与历史消息，以 `message_id` 去重；
- `resources`：媒体 Key、下载状态、路径和错误码；
- `sync_state`：每个群最近一次补采结果。
- `student_bindings`：机构学生编号、群、外部成员的人工确认绑定；
- `binding_audit`：绑定和解绑操作的审计记录。

中心数据库一期新增：

- `schema_migrations`：数据库迁移版本；
- `people`：学生、教学老师、教务和其他人员主档；
- `feishu_identities`：人员与当前应用 Open ID 的对应关系；
- `roster_import_runs`：名册导入记录；
- `chat_onboarding_cases`：新群、旧群补全和成员变化任务；
- `student_chat_assignments`：学生与活动群关系；
- `student_teacher_assignments`：学生与主要教学老师关系；
- `student_admin_assignments`：学生与负责教务关系；
- `card_deliveries`：确认卡片发送记录；
- `business_audit`：业务操作审计；
- `message_processing`：文本、富文本和文件元数据标准化结果。

旧数据库第一次打开时会先使用 SQLite Backup API 创建：

```text
data/backups/feishu-pre-migration-v1-<时间>.db
```

再执行版本化迁移。重复启动不会重复迁移或重复生成同一轮备份。

查看统计：

```powershell
.\.venv\Scripts\python.exe db_tool.py status
```

重试标准化失败的消息：

```powershell
.\.venv\Scripts\python.exe db_tool.py retry-processing --limit 100
```

重新导入现有 JSON/JSONL（可重复运行，不会产生重复记录）：

```powershell
.\.venv\Scripts\python.exe db_tool.py import
```

`events/`、`archive/` 和 `data/` 均包含聊天或学生数据，已被
`.gitignore` 排除，不应提交到代码仓库。

## 群与学生绑定

程序不会根据群名或昵称自动猜学生身份。先查看尚未绑定的候选群：

```powershell
.\.venv\Scripts\python.exe binding_tool.py candidates
```

由教务确认后，使用机构内部学生编号建立绑定：

```powershell
.\.venv\Scripts\python.exe binding_tool.py bind `
  --student-id STU-001 `
  --chat-id oc_xxx `
  --confirmed-by "教务姓名" `
  --notes "教务已核对"
```

群内只有一个活动外部成员时会自动选中。如果存在多个外部成员（例如学生
和家长），命令会拒绝绑定，必须增加：

```powershell
--external-member-id ou_xxx
```

查看绑定：

```powershell
.\.venv\Scripts\python.exe binding_tool.py list
```

按学生查看其当前绑定群的消息：

```powershell
.\.venv\Scripts\python.exe binding_tool.py messages `
  --student-id STU-001 `
  --limit 20
```

解绑不会删除历史，只会停用当前绑定并保存审计记录：

```powershell
.\.venv\Scripts\python.exe binding_tool.py unbind `
  --student-id STU-001 `
  --actor "教务姓名" `
  --reason "学生更换教辅群"

.\.venv\Scripts\python.exe binding_tool.py audit --student-id STU-001
```

活动绑定对 `student_id`、`chat_id` 和外部成员 Open ID 均做唯一约束，
避免一个学生或群被重复绑定。

上述 `binding_tool.py` 是兼容旧数据的命令。新群应使用下述中心人员名册和
接入任务，不再依赖“群内唯一外部成员就是学生”的假设。

## 中心人员名册

模板：

```text
名册模板.csv
outputs/center-db-phase1/名册模板.xlsx
```

固定字段：

| 字段 | 说明 |
|---|---|
| 人员类型 | `student`、`teaching_teacher`、`academic_admin`、`other` |
| 机构编号 | 机构内部唯一编号；学生编号应按文本保存，如 `0001` |
| 姓名 | 允许重名，界面会同时显示编号 |
| 状态 | `active` 或 `inactive` |
| 可处理新群 | 仅教务可填写“是”；全库必须恰好一名活动默认管理员 |
| 飞书OpenID（可选） | 已知时填写；默认管理员必须填写 |
| 备注 | 可选 |

复制模板、填写真实人员信息和默认教务 Open ID 后，再校验和 dry-run。未填写的
原始模板会因占位 Open ID 而校验失败，这是为了避免误导入：

```powershell
.\.venv\Scripts\python.exe roster_tool.py validate `
  --file .\正式名册.xlsx

.\.venv\Scripts\python.exe roster_tool.py import `
  --file .\正式名册.xlsx `
  --dry-run
```

确认无误后正式导入：

```powershell
.\.venv\Scripts\python.exe roster_tool.py import `
  --file .\正式名册.xlsx `
  --actor "教务姓名"

.\.venv\Scripts\python.exe roster_tool.py list --type student
```

卡片不能临时创建人员。缺少学生、教学老师或教务档案时，任务会保持
`blocked_roster`，需要先修改并重新导入名册。

## 新群确认卡片

### 飞书后台配置

在“事件与回调”中增加“卡片回传交互”，使用长连接接收
`p2.card.action.trigger`，然后创建并发布一个新应用版本。无需公网回调地址。

应用还需要现有的：

```text
im:message:send_as_bot
```

完成后台发布后重启采集器。

### 自动流程

```text
机器人进群
→ 写入接入任务
→ 自动同步群信息与成员
→ 匹配人员名册
→ 私聊加机器人者或默认教务
→ 卡片一次确认学生、教学老师和负责教务
→ 原子写入三组关系和审计
```

确认卡片不会发到学生教辅群。若成员尚未同步，系统每 30 秒重试；正常运行
时仍按原配置执行历史补采。

任务状态：

- `pending_sync`：等待群成员同步；
- `pending_confirmation`：等待教务确认；
- `blocked_roster`：名册或默认管理员不完整；
- `blocked_conflict`：学生、群或 Open ID 存在活动关系冲突；
- `confirmed`：三组关系已建立；
- `cancelled`：已取消或机器人离群；
- `failed`：人工标记异常或系统失败。

管理命令：

```powershell
.\.venv\Scripts\python.exe onboarding_tool.py list
.\.venv\Scripts\python.exe onboarding_tool.py show --case-id 1
.\.venv\Scripts\python.exe onboarding_tool.py resend --case-id 1
.\.venv\Scripts\python.exe onboarding_tool.py cancel `
  --case-id 1 --reason "测试任务"
```

`resend` 只把任务加入重发队列，运行中的采集器会发送卡片，因此命令行不需要
接触 App Secret。

## 按人员归属查询

只有完成中心关系确认的群，才会出现在正式人员查询中：

```powershell
# 查看人员档案
.\.venv\Scripts\python.exe people_tool.py show `
  --organization-id 0001 --type student

# 按学生、教学老师、教务或群查询
.\.venv\Scripts\python.exe people_tool.py messages --student-id 0001
.\.venv\Scripts\python.exe people_tool.py messages --teacher-id T001
.\.venv\Scripts\python.exe people_tool.py messages --admin-id A001
.\.venv\Scripts\python.exe people_tool.py messages --chat-id oc_xxx
```

查询结果会同时包含学生、教学老师、负责教务、标准化文本及原始消息来源。
图片和语音仅保留资源关系，本阶段不做 OCR 或语音转写。

## 办公室常开机部署

推荐使用 Windows 任务计划程序，并以保存 DPAPI 凭证的同一 Windows 用户
在登录时启动。优点是无需保存 Windows 登录密码，也不会显示 PowerShell
窗口。

部署前：

- 已运行 `save-credentials.ps1`；
- 办公电脑使用固定 Windows 用户；
- 电脑允许联网；
- Windows 电源设置不应自动睡眠或休眠；
- 先关闭手动运行的 `start.ps1` 窗口。

安装自动启动任务：

```powershell
.\install-autostart.ps1
```

安装后可注销并重新登录验证，或立即启动：

```powershell
Start-ScheduledTask -TaskName FeishuChatCollector
```

也可以安装时直接请求启动：

```powershell
.\install-autostart.ps1 -StartNow
```

查看任务、进程和最近日志：

```powershell
.\deployment-status.ps1
```

日志保存在：

```text
logs/collector.log
```

卸载自动启动任务：

```powershell
.\uninstall-autostart.ps1
```

卸载不会删除凭证、数据库、事件、归档、媒体或日志。

运行规则：

- 当前用户登录时隐藏启动；
- 异常退出后 1 分钟自动重启；
- 任务计划程序禁止重复启动同一任务；
- 采集器自身另有单实例锁；
- 默认每 30 分钟补采最近 48 小时；
- 锁屏不影响运行；
- 电脑重启后必须登录该 Windows 用户一次；
- 睡眠、休眠、关机和断网期间不能实时接收，恢复后由历史补采覆盖。

若要求电脑重启后无人登录也立即运行，需要改为专用 Windows 服务账号方案，
并由该账号重新保存 DPAPI 凭证。

## 当前尚未完成

当前已支持办公室常开机的登录时自动启动。尚未覆盖的是“重启后无人登录
也运行”的 Windows 服务模式。若以后改为服务，服务应使用专用 Windows
账号，并由该账号保存凭证。不要把 App Secret 直接写进脚本、计划任务参数
或明文 `.env`。
