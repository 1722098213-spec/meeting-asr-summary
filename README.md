# 智能会议音频记录与摘要生成系统

一个基于 Flask 的本地会议助手：把会议录音（上传文件或麦克风实时录音）转成文字，再自动生成会议摘要、待办事项和关键词。

面向毕业设计场景，全部在本机运行，不需要数据库和服务器部署。

## 功能

**两种音频输入方式**

- 文件上传：支持 mp3 / wav / m4a / aac / flac，单个文件不超过 50MB
- 麦克风实时录音：边说边出文字，支持暂停 / 继续 / 停止，可随时清除误识别内容

**语音转写**

- 基于通义 Fun-ASR 实时接口（`fun-asr-realtime`）
- 前端通过 WebSocket 上传 16kHz 单声道 PCM 音频块，后端实时回推识别结果

**AI 内容处理**

- 会议摘要：简略 / 正常 / 详细三档长度，可重新生成
- 待办事项提取：任务、负责人、截止时间
- 关键词提取与高亮：前端词频统计，在转写文本中标注

**管理与导出**

- 会议主题自动命名（按内容生成，不用文件名）
- 历史会议列表、关键词搜索、详情回看，最多保留 50 条
- 导出 TXT / Markdown
- 会议统计：音频时长、识别耗时、摘要耗时、总耗时
- 浅色 / 深色两种界面主题

## 技术栈

| 层次 | 选型 |
| --- | --- |
| 后端 | Python 3.11、Flask 3.1、Flask-SocketIO |
| 语音识别 | DashScope Fun-ASR Realtime（WebSocket 流式） |
| 摘要与待办 | 通义千问 `qwen3.8-flash`（OpenAI 兼容接口） |
| 音频处理 | ffmpeg（统一转码为 16kHz 单声道 wav） |
| 前端 | 原生 HTML / CSS / JavaScript，无框架、无构建步骤 |
| 数据存储 | 本地 `history.json`（不依赖数据库） |

## 目录结构

```
bishe/
├── main.py              # Flask 后端：上传、实时转写、摘要、历史记录
├── templates/
│   └── index.html       # 单文件前端（内联 CSS / JS）
├── requirements.txt     # 依赖清单
├── .env.example         # 环境变量模板
├── tmp_audio/           # 临时音频目录，运行时自动创建
└── history.json         # 历史会议数据，运行时自动创建
```

## 快速开始

**1. 准备环境**

需要 Python 3.11+ 和 ffmpeg。ffmpeg 需加入系统 PATH，否则音频转码会失败。

```bash
# 验证 ffmpeg 可用
ffmpeg -version
```

**2. 安装依赖**

```bash
pip install -r requirements.txt
```

**3. 配置 API Key**

复制 `.env.example` 为 `.env`，填入自己的阿里云百炼 API Key：

```
DASHSCOPE_API_KEY=sk-你的密钥
```

Key 在 [百炼控制台](https://bailian.console.aliyun.com/) 的「API-KEY 管理」中创建。`.env` 已被 `.gitignore` 排除，不会被提交。

**4. 启动**

```bash
python main.py
```

浏览器打开 <http://127.0.0.1:5000>。

> 麦克风功能必须在 `127.0.0.1` 或 `localhost` 下访问，用局域网 IP 打开浏览器会拒绝麦克风权限。

## 接口说明

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/upload` | 上传音频文件，表单字段 `audio`、`length`（short/normal/long） |
| POST | `/api/regenerate` | 按已有转写文本重新生成摘要，JSON：`transcript`、`length` |
| GET | `/api/history` | 获取历史会议列表 |
| POST | `/api/history/save_live` | 保存实时录音生成的会议记录 |
| POST | `/api/history/delete` | 删除单条记录，JSON：`id` |
| POST | `/api/history/clear` | 清空全部历史记录 |

WebSocket 事件：

- 上行：`start_asr`、`audio_chunk`（base64 PCM）、`stop_asr`
- 下行：`asr_started`、`asr_result`（partial / final）、`asr_completed`、`asr_error`、`asr_stopped`

## 实现要点

- 浏览器采集单声道音频，关闭回声消除与降噪后按 4096 采样分块，降采样到 16kHz 并转成 16bit PCM 的 base64 发给后端
- 暂停录音时仍持续发送静音帧，避免服务端因长时间无音频断开连接
- 上传的音频先用 ffmpeg 统一转码，再送 Fun-ASR 文件识别，避免格式兼容问题
- 摘要提示词按三档长度切换，待办事项要求模型输出「任务 + 负责人 + 截止时间」结构化内容

## 已知限制

- 单机单用户，没有登录和权限体系，也没有数据库
- 不支持说话人分离，多人会议无法区分谁说了什么
- 仅支持中文，未做多语言适配
- 历史记录存 JSON 文件，超过 50 条按时间淘汰，不适合长期归档
- 依赖第三方云服务，离线环境无法使用

## 说明

本项目为个人毕业设计作品，代码用于学习与答辩演示。
