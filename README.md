# qq_bot_shu_2026（鼠哥 Bot）

QQ 机器人，基于 **OneBot v11** 协议（内置 SnowLuma 协议端）。触发词驱动，插件化，
支持打卡、抽签/骰娘、天气、B 站解析、网易云点歌、生图、表情包、语音合成、
私聊变声转发、QQ 空间说说、WoD 战报等功能。

- 程序本体：Python，只依赖少量第三方库
- 协议端：SnowLuma（压缩包随项目放在 `vendor/`，首次启动自动安装，自带 Node 运行时）
- 所有账号、密码、Cookie、群号只保存在本机 `data/`，**不会进入版本库**

---

## 一、快速开始（Windows）

1. 安装 **Python 3.11 或 3.12**：<https://www.python.org/downloads/>
   安装时务必勾选 **Add python.exe to PATH**。
2. 下载/解压本项目，双击 **`启动.bat`**。
3. 首次启动会自动完成：
   - 创建 `.venv` 并安装 Python 依赖；
   - 解压并启动 SnowLuma（无需另装 Node.js）；
   - 生成 `data/config.json`、`data/group/config.json` 等本机配置；
   - 打开 <http://127.0.0.1:5099>，并在控制台打印 WebUI 初始账号密码。
4. 在浏览器里同意 SnowLuma 条款，用手机 QQ **扫码登录**。
5. 登录成功后机器人会自动识别自身 QQ 并连接。进入目标群发送
   `启用功能.天气`（或 `启用全部功能`）即可开始使用。

停止：关闭机器人控制台，或双击 **`停止.bat`**（会一并停止本目录启动的 SnowLuma）。

> 后续启动同样双击 `启动.bat` 即可；已安装的依赖和协议端不会重复安装。

---

## 二、首次启动会看到什么

- 控制台会列出「尚未配置」的项目（密钥、Cookie、群白名单等），
  **程序会继续运行，相关功能自动跳过**，不会因为缺信息退出。
- SnowLuma 初始 WebUI 密码只显示一次，同时保存在：
  `data/log/协议端初始凭据.txt`。登录后请立即修改密码。
- SnowLuma 若已在运行（例如上次没有关闭），启动脚本会直接复用，不会重复启动。
- 机器人连接协议端失败时只会周期性重试并提示，不会报错退出。

---

## 三、配置文件

首次启动自动生成，**真实值只保存在本机，已被 `.gitignore` 隔离**。

### `data/config.json`
| 键 | 说明 |
|----|------|
| `bot_qq` | 机器人 QQ；登录协议端后自动识别，一般无需手填 |
| `deepseek_api_key` | DeepSeek API Key；用于生图提示词优化、说说文案。不填也能启动 |
| `网易云cookie` | 网易云点歌 Cookie；可选 |
| `draw` / `gpu` | ComfyUI 生图后端与本机模型参数；没有后端可不填 |
| `qzone` | QQ 空间说说自动发布；默认关闭 |
| `wod` | WoD 战报账号；默认关闭 |
| `rvc` | 私聊语音变声转发；需要本机 RVC 服务 |
| `xiangbao` | 香包服务域名（账号数据在 `data/香包/`） |

### `data/group/config.json`
群功能白名单：`功能 -> 允许使用的群号列表`。未启用的群**完全静默**，不回复任何内容。

```json
{
  "功能": {
    "天气": [123456789],
    "B站解析": [123456789],
    "画": [123456789]
  }
}
```

### 其它本机配置
| 文件 | 用途 |
|------|------|
| `data/group/group_alias.json` | 群别名 → 群号；私聊跨群发送语音时使用 |
| `data/bilibili_cookie.txt` | B 站 Cookie；可选 |
| `data/voice_config.json` | GPT-SoVITS 音色；可复制 `data/voice_config.example.json` 修改 |
| `data/rvc_config.json` | RVC 变声音色；可复制 `data/rvc_config.example.json` 修改 |
| `data/香包/data.json` | 香包账号数据；不使用该功能可忽略 |

---

## 四、常用指令

### 群聊
| 指令 | 说明 |
|------|------|
| `启用功能.天气` | 给当前群启用某个功能 |
| `删除功能.天气` | 关闭当前群某个功能 |
| `启用全部功能` / `禁用全部功能` | 批量开关（`变声转发` 等敏感功能需单独启用） |
| `鼠哥菜单` | 查看指令菜单图片 |
| `画.2 少女` | 生图（需 ComfyUI 后端） |
| `打卡` / `dk` | 打卡（需在 `打卡群` 里配置当前群） |
| `天气.北京` | 天气查询 |
| `解析.BV号` / `解析.链接` | B 站视频解析 |
| `战报` | WoD 战报（需配置 `wod`） |

### 私聊（仅机器人自己的 QQ 可用）
| 指令 | 说明 |
|------|------|
| `启用功能.天气.群号` | 远程启用某群功能 |
| `代号.名称.群号` | 管理群别名 |
| `说说.帮助` | 说说功能指令 |
| `变声.开始@代号` | 开始私聊语音变声转发 |
| `鼠哥菜单` | 查看菜单 |

> 群里未启用功能的群不会收到任何回复；这是有意设计，避免打扰。

---

## 五、可选外部后端

以下后端**都不是启动必需**，没有安装时对应功能会自动跳过或给出明确提示：

| 功能 | 依赖 | 默认地址 |
|------|------|----------|
| 生图 / 表情包 / 视频 | ComfyUI | `http://127.0.0.1:8188` |
| 语音合成（TTS） | GPT-SoVITS | `http://127.0.0.1:9880` |
| 私聊变声转发 | RVC API | `http://127.0.0.1:8000` |
| WoD 战报截图 | Playwright + Chromium | — |

WoD 需要额外安装浏览器：

```bat
.venv\Scripts\python.exe -m pip install playwright
.venv\Scripts\python.exe -m playwright install chromium
```

---

## 六、隐私与安全

- `data/` 存放全部运行时数据：账号、Cookie、API Key、群号白名单、聊天归档、
  日志与生成文件。仓库只包含脱敏模板（`*.example.json`）。
- SnowLuma 的登录态、WebUI 密码、OneBot 配置同样只在本机 `snowluma/` 与
  `data/log/` 中，不会上传。
- 分发/上传前请确认不要提交 `data/`、`snowluma/`、`back_up/`、`wuguan/` 等目录。
- SnowLuma 是第三方软件，压缩包内附 EULA 与 PRIVACY，使用前请阅读并遵守。

---

## 七、常见问题

**一直提示「尚未连接到协议端」**
：确认 SnowLuma 已启动，并已在 <http://127.0.0.1:5099> 扫码登录；
登录前 OneBot 服务不会就绪，机器人会自动重试。

**端口 3000 / 3001 / 5099 被占用**
：本机可能已有另一个协议端在运行；先关闭旧实例再启动。

**配置文件写坏了**
：启动时自动把损坏文件备份为 `data/config.json.broken_时间戳`，
并重新生成默认配置；可对照备份恢复自己的设置。

**生图提示「后端未就绪」**
：说明本机没有运行 ComfyUI，或 `data/config.json` 的 `draw` / `gpu`
路径未填写。不使用生图可忽略。

**WoD 登录失败**
：检查 `data/config.json` 的 `wod.auth` 账号密码或 Cookie；不需要战报可把
`wod.enable` 改为 `false`。

**如何更新**
：用新版本覆盖代码与 `vendor/`，**保留 `data/` 和 `snowluma/`**；重新运行
`启动.bat` 即可。

---

## 八、目录结构

```
qq_bot_shu_2026/
  main.py                 # 入口：连接协议端、分发消息
  bootstrap.py            # 首次运行引导：配置生成、SnowLuma 安装/启动
  启动.bat / 停止.bat       # Windows 一键启动 / 停止
  requirements.txt        # Python 依赖
  base_plugin.py          # 插件基类
  plugin_loader.py        # 插件动态加载
  modules/                # 群聊 / 私聊 / 骰娘路由
  services/               # 生图、语音、说说、WoD、日志等服务
  core/                   # 生图队列、骰娘规则、梗图等内核
  module/RVC_AI/          # TTS 调用
  assets/meme/            # 梗图素材
  data/                   # 本机配置与运行时数据（不入库）
  vendor/                 # SnowLuma 压缩包
  snowluma/               # 首次启动自动解压的协议端（不入库）
```

---

## 九、开发者

```bat
:: 运行单元测试
.venv\Scripts\python.exe -m unittest discover -s tests -t .
```

新增群功能时，请遵守「未启用群完全静默」规则：白名单未命中时不回复、
不私聊、不写业务数据，并补一条对应测试。

---

## 十、第三方组件

- **SnowLuma**：QQ 协议端，版权归其作者所有；本项目仅随包携带官方分发包，
  使用与再分发请遵守 `snowluma/EULA.md` 与 `snowluma/PRIVACY.md`。
- 梗图素材来源于网络，仅用于娱乐；如有侵权请联系删除。
