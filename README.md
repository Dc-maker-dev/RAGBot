# RAGBot · 让知识自有来处

一个跑在自己电脑上的中文资料问答工作区。把政策文件、教材、论文放进来，用对话提问；答案带出处，可以回到原文核对，也可以生成概念思维导图和知识网络。

> 定位：**个人自托管、自带 API Key**。不是公网 SaaS；仓库内置一份行测公共知识库（Git LFS），不包含任何 API Key。
>
> 源码与更新：https://github.com/Dc-maker-dev/RAGBot

## 第一次使用（五步）

> 下面的截图来自本机开发环境，示例邮箱 `demo@example.com` 只是占位，不是真实账号。

### 1. 注册

打开 `http://127.0.0.1:8863`，点右上角「注册」，填邮箱和密码（至少 8 位），两次密码一致即可。不需要邀请码。

![注册](docs/images/01-register.png)

### 2. 填自己的智谱 API Key

左下角头像 →「设置」→「API 接入」→ 粘贴你自己的 Key → 点「测试连接」→ 保存。费用走你自己的智谱账号。

![API 接入](docs/images/02-api-key.png)

### 3. 上传资料

左侧「资料」→「添加资料」→ 选择文件 → 新建知识库 → 上传并解析。支持 PDF / TXT / MD / CSV / DOCX，单份不超过 25MB。扫描版 PDF 没有文字层，本项目不做 OCR，需要先转成文字版。

![添加资料](docs/images/03-upload.png)

### 4. 提问并核对出处

回到「对话」，点输入框左侧 `＋` 选择知识库，输入问题。回答里的数字小圆点是引用，点开可以回到原文核对。回答字号可以在「设置 → 问答偏好 → 阅读字号」切小 / 标准 / 大。

![提问与引用](docs/images/04-ask.png)

### 5. 看概念图和知识网络

顶部「知识地图」→「思维导图」看概念层级；切到「知识网络」看术语共现。第一次生成思维导图要调一次模型，约 20–30 秒，之后直接读缓存。

![思维导图](docs/images/05-mindmap.png)

![知识网络](docs/images/06-graph.png)

---

## 一、它能做什么

- **资料问答**：向量 + BM25 + RRF + 重排；回答带引用，点引用能定位原文。
- **概念思维导图**：按知识库生成概念层级图，点节点看摘要和相关片段；生成一次后缓存。
- **知识网络**：从真实片段抽术语，按同片共现连成可拖拽、可缩放的网络。
- **对比表格**：地区/年度/实体对比会出结构化表格，并保留出处。
- **学术论文**：有目录的 PDF 按目录切章节，参考文献/致谢不入库。
- **翻译**：在原文里选中英文段落，点浮出的「译」，弹出中文译文。
- **多账号**：邮箱密码登录、开放注册、每日额度；每个账号填自己的 API Key。
- **流式回答**：边生成边渲染 Markdown 和公式（KaTeX 已内置，离线可用）。
- **阅读字号**：回答、原文、笔记可切「小 / 标准 / 大」三档，不改变界面布局。

---

## 二、Windows 傻瓜式安装

> **拿到的是压缩包？** 解压后直接从「3. 建虚拟环境」开始，跳过下面的 `git clone` 和 `git lfs pull`——代码和内置知识库都已经在包里。请解压到有写权限的目录（如桌面或 D 盘），不要放在 `Program Files` 下。

### 1. 装 Python 3.11

到 <https://www.python.org/downloads/> 下载 **Python 3.11**，安装时勾选 **Add Python to PATH**。

打开 PowerShell，确认版本：

```powershell
python --version
```

应显示 `Python 3.11.x`。**请务必用 3.11**：本项目锁定的 numpy 1.26.4 没有 3.13 的安装包，3.12 也未验证。

### 2. 下载代码（需要 Git LFS）

内置的行测知识库用 Git LFS 存储，约 320MB。Git for Windows 一般自带 LFS，先确认：

```powershell
git lfs version
```

如果提示没有命令，先安装 Git LFS，再执行：

```powershell
git lfs install
git clone https://github.com/Dc-maker-dev/RAGBot.git
cd RAGBot
git lfs pull
```

> 建议用 `git clone`，不要用 **Download ZIP**：ZIP 里的 LFS 文件可能是指针，知识库会残缺。
> 如果只想要代码、不需要内置行测库，克隆后删除 `data/builtin` 和 `data/kb_registry.json` 即可。
>
> 上面这条只针对 GitHub 的 “Download ZIP”。课程提交用的压缩包由我们打包，里面是完整的知识库文件，不受影响。

### 3. 建虚拟环境并装依赖

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements-web.txt
```

国内网络慢可以加镜像：

```powershell
pip install -r requirements-web.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

### 4. 启动

```powershell
python design_crane\serve.py --port 8863
```

或运行根目录的 `start.ps1`。看到 `RAGBot 前端: http://127.0.0.1:8863/` 后，浏览器打开：

**<http://127.0.0.1:8863>**

### 5. 注册并登录

打开页面 → 点「注册」→ 填邮箱和密码（至少 8 位）→ 直接进入工作区。

**不需要邀请码，也不需要建管理员账号。** 每个部署自己注册一个普通账号即可。

注册后到「设置 → API 接入」填自己的智谱 Key。注意：**把 Key 写在 `.env` 里只有管理员账号会用它**，普通账号仍然要在设置页填一次；按上面的五步教程走就不会踩到。

### 6. 填自己的 API Key

登录后：左下角头像 →「设置」→「API 接入」→ 粘贴你自己的智谱 Key → 测试连接 → 保存。

> 费用走你的智谱账号。服务器 `.env` 里的 Key 默认只作为本机兜底，普通账号不会自动使用；不要把自己的 Key 提交到 Git。

### 7. 上传资料并提问

1. 左侧点「资料」→「添加资料」；
2. 选一个 PDF/TXT/MD/DOCX，资料类型选「自动识别」；
3. 上传并解析，等状态完成；
4. 回到「对话」，点输入框左侧 `＋` 选择刚建的知识库；
5. 输入问题，回车。

---

## 三、macOS / Linux

```bash
cd ~
git clone https://github.com/Dc-maker-dev/RAGBot.git
cd RAGBot
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-web.txt
python design_crane/serve.py --port 8863
# 浏览器打开 http://127.0.0.1:8863 → 注册 → 设置里填自己的 Key
```

打开 <http://127.0.0.1:8863>。

---

## 四、知识库隔离规则

- 每个账号上传的知识库，**默认只有自己可见**；
- **行测公共知识库**（仓库内置）标记为公共库，所有登录账号都可以检索和提问；
- 账号不能读取、提问、查看原文或删除别人的私有库；
- 上传、改名、删除自己的库由本人完成；公共库只读；

当前版本按个人使用设计；多账号只用于测试隔离和额度。

### 内置行测公共库

仓库已经通过 Git LFS 自带行测公共库，启动后直接能在「资料」里看到，不需要额外导入。

如果你删除了 `data/builtin`，或者想把库搬到另一台机器：

```bash
# 有库的机器
python scripts/share_kb.py export --kb policy_cn_exam --out policy_cn_exam.zip

# 目标机器
python scripts/share_kb.py import --zip policy_cn_exam.zip
```

导入后重启服务，所有登录账号都能使用这个公共库（只读）。

---

## 五、别人来测试（可选）

不需要邀请码。把你的地址发给对方，对方打开 → 注册 → 登录 → 在设置里填自己的 Key 即可。

同一台机器开给局域网访问：

```powershell
python design_crane\serve.py --host 0.0.0.0 --port 8863
```

对方访问 `http://你的局域网IP:8863`。只在可信网络内使用，不要直接映射到公网。
Windows 第一次可能会弹防火墙提示，选择允许「专用网络」。

---

## 六、常见问题

**pip 安装报编码错误**
用 Python 3.11，并确认 `requirements-web.txt` 是仓库原文件（不要用记事本另存成 GBK）。

**PowerShell 提示“禁止运行脚本”**
激活虚拟环境被拦下时，可以不激活，直接用绝对路径装依赖并启动：

```powershell
.venv\Scripts\python -m pip install -r requirements-web.txt
.venv\Scripts\python design_crane\serve.py --port 8863
```

**启动提示没有 API Key / 提问提示先填 Key**
普通账号在「设置 → API 接入」填自己的 Key；`.env` 里的 Key 只有管理员账号会用到，普通账号即使写了 `.env` 也要在设置页填一次。

**上传后一直“处理中”**
看启动终端是否有报错；PDF 可能是扫描版（没有文字层），本项目不做 OCR，需要先转文字。

**思维导图第一次很慢**
第一次要调用一次模型，约 20–30 秒；生成后会缓存，第二次打开直接显示。

**端口被占用**
换一个端口：`python design_crane\serve.py --port 8864`。

**`git lfs pull` 失败 / 内置库下载不动**
GitHub 免费 LFS 流量每月 1GB，几个人同时克隆可能用完。可以先跳过内置库：删除 `data\builtin` 和 `data\kb_registry.json`，服务照常启动，自己上传资料即可；需要行测库时，把分享者发来的 `policy_cn_exam` 文件夹解压到 `data\builtin\`，再执行 `git checkout -- data/kb_registry.json`，重启即可。

**别人打不开局域网地址**
确认在同一 Wi-Fi/Tailscale 网络、防火墙允许 Python、地址是 `http://` 不是 `https://`。

---

## 七、测试

```bash
pytest tests -q
```

仓库只带不依赖私有语料的冒烟测试；开发环境的完整回归集约 2000 条，依赖内部语料，未随仓库分发。

---

## 八、已知限制

- 扫描版 PDF 不做 OCR；表格/图形列关系由文本提取决定，关键数字请回原文核对。
- 首次生成思维导图需要一次模型调用（约 20–30 秒），之后读缓存。
- 知识网络是词共现统计，不是人工整理的知识本体。
- 单进程 + 本地 SQLite/Chroma，适合个人和小范围使用；高并发公网服务需要换 Postgres/对象存储/任务队列。
- 单账号上传的资料只对自己可见。公开运营仍需 HTTPS、Key 加密、计费与合规评估。

---

## 九、许可

MIT，版权归 **hycia**。见 [LICENSE](LICENSE)。
