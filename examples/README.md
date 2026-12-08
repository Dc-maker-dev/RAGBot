# 示例

这个目录只放可以公开的示例配置，不放真实语料。

`kb_registry.example.json` 演示如何登记一个团队共用的行测/政策知识库。把真实知识库目录放到
`data/kbs/<kb_id>/` 后，按示例在 `data/kb_registry.json` 中加一条即可。

```bash
cp examples/kb_registry.example.json data/kb_registry.json
```

`data/` 不会进 Git；团队通过私有渠道分发语料或共享同一台服务。
