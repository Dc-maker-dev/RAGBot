# RAGBot · 让知识自有来处

一个跑在自己电脑上的中文资料问答工作区。把政策文件、教材、论文放进来，用对话提问；答案带出处，可以回到原文核对。

> 当前定位是**自带 API Key、单团队自托管**。不是公网 SaaS，也不包含任何预置语料或 API Key。

## 能做什么

- **资料问答**：多知识库检索（向量 + BM25 + RRF + 重排），回答逐句带引用，点引用可定位原文。
- **资料大纲 → 概念思维导图**：按知识库生成概念层级图，点节点看摘要和相关片段；结果缓存，第二次打开秒开。
- **知识网络**：从真实片段里抽术语，按同片共现连成可拖拽、可缩放的网络图。
- **对比与表格**：地区/年度/实体对比题会出结构化表格，并保留出处。
- **学术论文解析**：有目录的 PDF 用 PyMuPDF 读取，按目录切章节；参考文献和致谢不入库。
- **翻译**：在原文阅读里选中一段英文，点浮出的「译」按钮，弹出中文译文。
- **多用户**：邮箱 + 密码登录，邀请码注册，按用户每日额度；每个用户可以在设置里填自己的智谱 API Key。
- **流式回答**：边生成边渲染 Markdown 与公式（KaTeX 已内置，不依赖 CDN）。

## 快速开始

推荐 **Python 3.11**、Windows / macOS / Linux。

```bash
git clone https://github.com/Dc-maker-dev/RAGBot.git
cd RAGBot
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements-web.txt
```

### 1. 配置 Key

两种方式，任选：

- 服务器级：复制 `.env.example` 为 `.env`，填写 `ZHIPUAI_API_KEY=...`（建库、检索、重排都需要它）；
- 用户级：登录后到「设置 → API 接入」填自己的 Key。留空则使用服务器配置。

### 2. 建管理员

```bash
python scripts/auth_admin.py init --email you@example.com --password "your-password"
```

后续可以发邀请码：

```bash
python scripts/auth_admin.py invite --note "给组员"
```

### 3. 启动

```bash
python design_crane/serve.py --port 8863
# 或 Windows: .\start.ps1
# 或 macOS/Linux: ./start.sh
```

打开 <http://127.0.0.1:8863>，用管理员账号登录，到「资料」上传文档，解析完成后即可在对话里选择这个知识库提问。

## 团队共用（推荐用法）

一个成员在自己的电脑上跑服务，其他成员通过局域网访问：

```bash
python design_crane/serve.py --host 0.0.0.0 --port 8863
```

- **所有已登录成员共享同一批知识库**：管理员上传一次，组员直接选用；当前是单团队模式，不做按用户隔离。
- 行测/政策主库可以放在 `data/kbs/` 下并在 `data/kb_registry.json` 注册，所有人共用；
- 只在可信局域网内使用；不要把端口直接暴露到公网；
- 每个人也可以在自己的机器上跑一份，用自己的 Key，互不影响。

### 把已有知识库搬过来

知识库是一个目录，至少包含 `chroma.sqlite3` 和 `kb_meta.json`：

```text
data/
├─ kb_registry.json
└─ kbs/
   └─ policy_cn_exam/
      ├─ chroma.sqlite3
      ├─ kb_meta.json
      └─ _source/
```

复制目录后，在 `data/kb_registry.json` 里加一条登记（`kb_id`、`dir`、`profile`、`display_name`、`description`），重启服务即可在「资料」里看到。

> `data/` 不会进 Git。语料、向量库和账号数据请通过你自己的私有渠道分发。

### 分发公共知识库（例如行测主库）

知识库目录太大，不适合放 GitHub。用一个离线压缩包私下分发：

```bash
# 在有库的机器上
python scripts/share_kb.py export --kb policy_cn_exam --out policy_cn_exam.zip

# 在组员的机器上
python scripts/share_kb.py import --zip policy_cn_exam.zip
```

导入后，这个实例上的所有登录成员都能在「资料」里看到并使用它；同一台服务器不需要每人复制一份。


## 目录结构

```text
design_crane/       # 前端 + stdlib HTTP 后端（serve.py）
ragbot/             # 检索、切片、生成、校验、缓存、账号、知识网络
profiles/           # 不同文档类型（政策/文学/论文/教材…）的切片与提示词配置
prompts/            # 各 profile 的问答提示词
scripts/            # 建管理员、建库等命令行工具
tests/              # 可在无私有语料时运行的冒烟测试
data/               # 运行时数据（不进 Git）
```

## 设计取舍

- **可溯源优先**：回答必须带引用；资料没有就说「资料未提及」，不拿常识硬补。资料未覆盖时会给一般性解释，并在底部用小字声明来源边界。
- **检索不调模型**：BM25 / 向量 / RRF 都是本地或向量库侧完成；只有生成、重排、翻译、思维导图会调用模型。
- **缓存分层**：答案缓存按语料版本失效；思维导图和知识网络落盘缓存，重复打开不重新生成。
- **公式与引用**：引用是正文旁的小圆点，行内公式/独立公式用 KaTeX 渲染；公式用 LaTeX 写。

## 测试

```bash
pytest tests -q
```

仓库只保留不依赖私有语料的冒烟测试。开发环境里的完整回归集（约 2000 条）依赖内部语料和冻结集，未随仓库分发。

## 已知限制

- 扫描版 PDF 不做 OCR；表格/图形列关系由文本提取决定，关键数字请回原文核对。
- 首次为某个知识库生成思维导图需要一次模型调用（约 20–30 秒），之后读缓存。
- 知识网络是词共现统计，不是人工整理的知识本体；文学库会优先保留人名/地名，但个别泛词仍可能出现。
- 单进程 + 本地 SQLite/Chroma，适合小团队自托管；高并发公网服务需要换成 Postgres/对象存储/任务队列。
- 当前为单团队模式：所有登录用户看到同一批知识库。若要公开运营，需要先做按用户隔离、Key 加密、计费与合规。

## 安全

- 默认只监听 `127.0.0.1`；用 `--host 0.0.0.0` 时请确认网络可信。
- `.env`、`data/`、用户 Key 都不要提交。用户 Key 存在本机账号数据库，接口只返回打码值。
- 上传和删除文档需要管理员；普通成员只能检索和提问。
- 发现安全问题请先私下联系维护者，不要直接公开 issue。

## License

MIT。见 [LICENSE](LICENSE)。
