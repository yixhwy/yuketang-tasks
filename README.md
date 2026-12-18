# Yuketang Tasks

一个课程无关的雨课堂任务识别与辅助完成工具。支持多区域登录、课程列表、任务扫描、讨论与作业的模型辅助作答。

> 请仅用于你本人有权操作的学习任务，并遵守课程和平台规则。模型生成的内容可能有误，提交前应自行检查。

## 功能范围

| 任务类型 | 能力 |
|---|---|
| 讨论（leaf_type 4） | 扫描；调用用户配置的模型 API 生成回答；可读取 PDF 附件文本 |
| 作业（leaf_type 6/19） | 扫描；调用模型 API 生成答案；支持单选、多选、判断、主观题 |
| 考试（leaf_type 5） | 仅扫描和识别，不自动作答、不自动交卷 |
| 视频、签到、课堂、其他 | 不处理 |
| 已过期任务 | 默认跳过 |
| 带倒计时/时限的任务 | 默认跳过 |
| 未支持的作业题型 | 明确报错，不提交部分答案 |

当前版本每次执行一个任务的 `--leaf-id`，没有一键批量执行入口。先用 `scan` 查看候选任务，再针对支持的讨论或作业执行命令。

## 安装

需要 Python 3.10 或更高版本。在项目根目录执行：

```bash
pip install -r requirements.txt
```

## 配置模型 API

默认使用官方 DeepSeek：

- 接口地址：`https://api.deepseek.com`
- 默认模型：`deepseek-chat`

项目不会把 API key 写入仓库，也不从 `config.json` 读取 key。请通过以下任一方式提供：

### 方式一：项目根目录 `.env`

在项目根目录创建 `.env` 文件：

```dotenv
DEEPSEEK_API_KEY=<你的 API key>
```

`.env` 已加入 `.gitignore`，不要提交到版本库。

### 方式二：系统环境变量

在运行命令的终端中设置 `DEEPSEEK_API_KEY`，或将其设置为用户级环境变量。

模型 API 的连接配置在 `config.json` 的 `deepseek` 段中：

```json
"deepseek": {
  "base_url": "https://api.deepseek.com",
  "models": ["deepseek-chat"],
  "api_key_env": "DEEPSEEK_API_KEY",
  "timeout_seconds": 60
}
```

`base_url`、`models` 和 `api_key_env` 可按需调整。若使用其他 OpenAI 兼容接口，请在本地配置中修改，不要把真实 key 写进仓库。

配置完成后运行：

```bash
python -m yuketang_agent llm-test
```

确认模型连接成功。

## 登录、状态与退出

```bash
python -m yuketang_agent login
python -m yuketang_agent status
python -m yuketang_agent logout
```

- `login` 显示二维码，使用微信扫码登录；登录信息只保存在本地 `data/` 目录。
- `status` 检查当前会话是否有效。
- `logout` 清除本地会话、二维码和浏览器 profile。雨课堂没有公开的远程退出接口；如需其他设备同步退出，请在浏览器中手动退出。
- 不要提交 `data/`、`.env` 或本地 `config.json`。

## 设置要操作的课程

先查看课程：

```bash
python -m yuketang_agent courses
```

可以在项目根目录创建本地 `config.json`（从 `config.example.json` 复制）并填写目标课程：

```json
"course_query": "课程名关键词",
"course_id": ""
```

也可以用命令行参数覆盖：

```bash
python -m yuketang_agent scan --course "课程名关键词"
python -m yuketang_agent scan --course-id <classroom_id>
```

项目没有内置的默认课程。未指定课程时，会列出候选课程并要求选择；匹配到多个课程时请使用 `--course-id`。

## 设置要扫描和完成的任务

`task_filter` 控制扫描范围：

```json
"task_filter": {
  "unfinished": true,
  "scored_only": true,
  "types": ["exam", "discussion", "homework"]
}
```

- `types` 可设为 `exam`、`discussion`、`homework` 的任意子集。
- 例如只看不计时优先的讨论和作业：

```json
"task_filter": {
  "unfinished": true,
  "scored_only": true,
  "types": ["discussion", "homework"]
}
```

`completion` 控制允许自动完成的范围与时间策略：

```json
"completion": {
  "allowed_kinds": ["discussion", "homework"],
  "skip_expired": true,
  "skip_timed": true
}
```

- `allowed_kinds` 默认只允许讨论和作业。
- `skip_expired: true` 会跳过已过截止时间的任务。
- `skip_timed: true` 会跳过带有倒计时/时限字段的任务。
- 考试目前无论如何配置都只扫描，不会自动提交。

### 扫描任务

```bash
python -m yuketang_agent scan --course "课程名关键词"
```

输出中的 `ID` 就是 `--leaf-id` 需要填写的任务 ID。扫描会保存快照到本地 `data/snapshots/`（已被 `.gitignore` 忽略）；如不需要这些记录，可以删除 `data/`。

### 完成讨论

```bash
python -m yuketang_agent discussion --course "课程名关键词" --leaf-id <leaf_id>
python -m yuketang_agent discussion --course "课程名关键词" --leaf-id <leaf_id> --submit --yes
```

默认只生成并显示回答，不提交；使用 `--submit` 才会提交。存在 PDF 附件时会下载附件到内存、提取文本并交给模型生成回答；无法提取文本时不会提交。回答由当前用户配置的模型 API 生成，不读取任何预置答案文件，也不会把答案正文保存到本地。

### 完成作业

```bash
python -m yuketang_agent homework --course "课程名关键词" --leaf-id <leaf_id>
python -m yuketang_agent homework --course "课程名关键词" --leaf-id <leaf_id> --submit --yes
```

作业答案由模型 API 生成，支持 `ProblemType` 1（单选）、2（多选）、5（主观题）、6（判断）。遇到其他题型会停止并报错，不会提交部分答案。默认同样为 dry-run，不保存答案记录。

### 测试模型连接

```bash
python -m yuketang_agent llm-test
```

需要已经设置 API key。

## 常见问题

- **没有 API key**：所有生成类命令都会报错。请设置 `DEEPSEEK_API_KEY` 后重试。
- **课程匹配到多个**：使用 `courses` 查看 `classroom_id`，然后传入 `--course-id`。
- **`status` 提示会话失效**：重新运行登录命令。
- **任务带时限或已过期**：默认跳过；可在 `completion` 中调整策略，但这不代表平台一定允许提交。
- **作业出现未支持题型**：本工具只支持上述题型，其他题型需手工处理。
- **没有找到答案记录**：本工具不保存答题正文；这是预期行为。

## 开发与测试

运行单元测试：

```bash
python -m unittest discover -s tests -v
```

测试不会调用真实模型 API，也不需要真实登录凭据。
