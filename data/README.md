# data/

这个目录默认**不进 Git**：里面是用户上传的资料、向量库、账号库和日志。随仓库提供的只有内置行测库（`data/builtin/`）、卷面/例题数据（`data/exam/`）和库登记表。

首次启动会自动创建所需子目录。

- 每个账号上传的知识库默认只对自己可见；
- 每个账号只能看到公共库和自己上传的库；
- 仓库内置的行测主库在 `data/builtin/policy_cn_exam`，通过 Git LFS 存储；`data/kb_registry.json` 已登记，登录后可直接使用（只读）；
- 卷面结构与官方例题在 `data/exam/`（`exam_structure.json`、`examples.jsonl`），随仓库提供，题库页和卷面页开箱可看；
- 成绩单 / 信任页的评测快照在 `data/trust/trust.json`，随仓库提供；口径以文件里的 note 和 boundaries 为准；
- 不要把 `data/`、`.env` 或任何 Key 提交到公开仓库。

搬运行测主库时，把整个库目录（含 `chroma.sqlite3`、`kb_meta.json`）放到
`data/kbs/<kb_id>/`，在 `data/kb_registry.json` 登记并设置 `"shared": true`；
也可以在有库的机器上执行 `python scripts/share_kb.py export ...`，在目标机器 `import`。
