# DeepSeek 真实模型 + 本地浏览器快速体验指南

> **安全与额度提醒**：切勿将真实 `LLM_API_KEY` 或服务器密码提交到 Git 仓库；每次体验结束后请点击页面「暂停 / 停止」并关闭 `LLM_ENABLED=false`，避免闲置消耗额度。

---

## 最快方式：一键启动脚本（自动启停 + 自动开浏览器）

在仓库根目录执行一条命令即可（凭证存放在被 `.gitignore` 自动忽略的本地 `.env.deepseek.local` 中，不进入 Git）：

```powershell
.\scripts\run_deepseek_local.ps1
```

脚本会自动完成：
1. 连接远端服务器并开启 `LLM_ENABLED=true`（`deepseek-chat`）；
2. 启动六服务并等待 `api`、`frontend` 健康检查通过；
3. 建立本机 `127.0.0.1:55173` 隧道并自动弹出本地浏览器；
4. 在终端按 **`Ctrl+C`** 结束时，**自动暂停所有运行中仿真**并将远端切回 `LLM_ENABLED=false`，防止闲置扣费。

---

## 方式一（手动步骤）：直连已部署的远端 Docker 六服务 + 本地浏览器访问

本机无需安装 Docker，直接复用已构建好的远端六服务目录 `/home/ubuntu/campus-stage3-20261129`（端口 `55173`）。

### 1. 开启远端 DeepSeek 调用开关

在本地 PowerShell 登录远端服务器（输入 SSH 密码后执行）：

```powershell
ssh ubuntu@<服务器IP>
```

进入部署目录，开启 `LLM_ENABLED=true` 并重启容器（若 `.env` 尚未填密钥，先编辑填入 `LLM_API_KEY=<你的DeepSeek_API_Key>`）：

```bash
cd /home/ubuntu/campus-stage3-20261129
sed -i 's/^LLM_ENABLED=false/LLM_ENABLED=true/' .env
sudo docker compose up -d --no-build
sudo docker compose ps
```

> 确认 `api`、`frontend`、`postgres`、`redis` 均为 `healthy`，`runtime` 与 `cognition` 均为 `Up`。

### 2. 建立本地端口转发

在本地**新开一个 PowerShell 窗口**运行（输入 SSH 密码后保持该窗口不要关闭）：

```powershell
ssh -L 55173:127.0.0.1:55173 ubuntu@<服务器IP> -N
```

### 3. 本地浏览器操作流程

1. 打开浏览器访问：`http://127.0.0.1:55173`
2. 在「实验配置」卡片点击 **「打开 v3 智能体混合预设」**（加载 `demo8_hybrid`：`6 core + 2 background`，已预置陈宇/林夏读书会改址与王悦/李沐摄影社打卡两条信息差线索）。
   - 如想省额度，可点击「保存实验」后直接看「模型预算（混合）」计数；也可以先体验页面中已有的 `Stage3 DeepSeek 涌现演示（干净闭环）`。
3. 依次点击：**「保存实验」→「创建运行」→「校验配置」→「启动运行」**。
4. 观察重点（约 10~25 秒内即可看到完整闭环）：
   - **顶部统计栏**：`模型预算（混合）` 实时显示 `已用 / 上限`；
   - **60×40 校园地图**：图书馆大厅（陈宇 ↔ 林夏）与食堂（李沐 ↔ 王悦）弹出 2~4 轮真实对话气泡，对话结束后林夏/李沐改道移动；
   - **右侧「校园角色」与「观察记忆」**：点击「林夏」查看 `重要度 X/10`（可观察到重要改址消息被模型升至 `8~10/10`，过时原计划被降至 `2~4/10`）；
   - **「发布通知」测试背景角色**：定向给背景角色「赵航」或「许安」发一条通知，观察其从日常规则升级为模型响应。
5. 观察完成后，**立即点击页面「暂停」或「停止」** 冻结仿真时钟与模型调用。

### 4. 体验结束：关闭开关防止误扣费

在远端 SSH 窗口执行：

```bash
cd /home/ubuntu/campus-stage3-20261129
sed -i 's/^LLM_ENABLED=true/LLM_ENABLED=false/' .env
sudo docker compose up -d --no-build
```

关闭本地端口转发 PowerShell 窗口（`Ctrl+C`）即可。

---

## 方式二：本机 Docker Desktop 一键运行（如本地已装 Docker）

1. 在仓库根目录复制示例配置：
   ```powershell
   Copy-Item .env.example .env
   ```
2. 编辑 `.env`（已被 `.gitignore` 忽略，不会被提交），修改以下几行：
   ```dotenv
   LLM_ENABLED=true
   LLM_PROVIDER=openai_compatible
   LLM_BASE_URL=https://api.deepseek.com/v1
   LLM_API_KEY=<你的DeepSeek_API_Key>
   LLM_MODEL=deepseek-chat
   LLM_TIMEOUT_SECONDS=20.0
   LLM_MAX_RETRIES=1
   LLM_MAX_CONCURRENCY=6
   DECISION_JOB_LEASE_SECONDS=60
   EMBEDDING_ENABLED=false
   ```
   > 如需同时开启可插拔 Embedding 语义检索（支持与 DeepSeek 分开配置供应商），将 `EMBEDDING_ENABLED=true` 并填入 `EMBEDDING_BASE_URL`、`EMBEDDING_API_KEY`、`EMBEDDING_MODEL`；关闭或超时时自动无感退化为 `topic_overlap`。
3. 启动六服务并访问 `http://127.0.0.1:5173`：
   ```powershell
   docker compose up -d --build
   ```

---

## 常用排错与额度监控命令（远端目录内执行）

```bash
# 1. 实时查看 cognition 决策与模型调用日志（已脱敏，不打印密钥）
sudo docker compose logs -f --tail=50 cognition

# 2. 统计本次累计 DeepSeek 调用次数、平均耗时与 Token 消耗
sudo docker compose exec -T postgres psql -U campus -d campus -c \
  "SELECT request_status, error_code, count(*), avg(latency_ms)::int AS avg_ms, avg(input_tokens)::int AS avg_in, avg(output_tokens)::int AS avg_out FROM model_calls GROUP BY 1, 2;"

# 3. 查看各运行状态与预算占用（确认无遗留 RUNNING 运行）
sudo docker compose exec -T postgres psql -U campus -d campus -c \
  "SELECT run_id, status, model_requests_used, model_requests_reserved, max_model_requests FROM runs ORDER BY created_at;"
```
